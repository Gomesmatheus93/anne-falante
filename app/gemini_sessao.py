"""
Ponte entre um navegador (WebSocket local) e uma sessão da Gemini Live API.

Navegador -> servidor
    binário: PCM 16 bits mono 16 kHz (microfone)
    texto JSON: {"tipo": "ptt_fim" | "fim_audio" | "reiniciar" | "latencia", ...}
                {"tipo": "modo", "valor": "auto" | "ptt"}
Servidor -> navegador
    binário: PCM 16 bits mono 24 kHz (voz da Ane)
    texto JSON: {"tipo": "config" | "estado" | "voz" | "interrompida" | "transcricao" | "turno_fim" | "erro", ...}
"""

import asyncio
import json
import logging
import time
import wave

from fastapi import WebSocket
from google import genai
from google.genai import types

from . import conversas
from .claude_cerebro import FERRAMENTA, INSTRUCAO_VOZ, CerebroClaude, ferramenta_gemini, mensagem_amigavel_claude
from .config import RAIZ, Config
from .liveavatar import SessaoLiveAvatar
from .persona import instrucao_sistema

log = logging.getLogger("ane")

MIME_ENTRADA = "audio/pcm;rate=16000"
MAX_FILA_ENTRADA = 150  # ~5 s de áudio; acima disso descartamos o mais antigo
SILENCIO_32MS = b"\x00" * 1024
MAX_GRAVACAO = 16000 * 2 * 15  # 15 s de microfone guardados para diagnóstico
PASTA_LOGS = RAIZ / "logs"


def salvar_wav(caminho, pcm16k: bytes):
    try:
        caminho.parent.mkdir(exist_ok=True)
        with wave.open(str(caminho), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(pcm16k)
    except OSError as e:
        log.warning("não foi possível salvar %s: %r", caminho, e)

_SENS_INICIO = {"alta": types.StartSensitivity.START_SENSITIVITY_HIGH,
                "baixa": types.StartSensitivity.START_SENSITIVITY_LOW}
_SENS_FIM = {"alta": types.EndSensitivity.END_SENSITIVITY_HIGH,
             "baixa": types.EndSensitivity.END_SENSITIVITY_LOW}


def montar_config(cfg: Config, handle: str | None) -> types.LiveConnectConfig:
    # A detecção automática fica sempre ligada. O modo "apertar espaço" é feito no navegador
    # (só envia áudio com a tecla pressionada) + audio_stream_end ao soltar. Motivo: testado em
    # dez/2026, retomar uma sessão trocando para detecção manual faz o modelo parar de responder.
    deteccao = types.AutomaticActivityDetection(
        disabled=False,
        start_of_speech_sensitivity=_SENS_INICIO.get(cfg.vad_inicio),
        end_of_speech_sensitivity=_SENS_FIM.get(cfg.vad_fim),
        prefix_padding_ms=cfg.vad_prefixo_ms,
        silence_duration_ms=cfg.vad_silencio_ms,
    )
    claude = cfg.usar_claude()
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=cfg.voz)
            )
        ),
        # Com o Claude como cérebro, o Gemini só ouve, chama a ferramenta e lê a resposta em voz alta.
        system_instruction=INSTRUCAO_VOZ if claude else instrucao_sistema(),
        tools=[ferramenta_gemini()] if claude else None,
        # transcrição da sua fala em português do Brasil (legenda melhor e menos "espanhol" imaginado)
        input_audio_transcription=types.AudioTranscriptionConfig(language_codes=["pt-BR"]),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(automatic_activity_detection=deteccao),
        # Retomada: permite reconectar mantendo o contexto (handle vale ~2 h).
        session_resumption=types.SessionResumptionConfig(handle=handle),
        # Compressão: permite sessões além do limite de 15 min de áudio.
        context_window_compression=types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow()
        ),
    )


def mensagem_amigavel(erro: Exception) -> str:
    t = f"{type(erro).__name__} {erro}".lower()
    if any(s in t for s in ("api key", "api_key", "permission", "401", "403", "unauthenticated")):
        return "A chave da API foi recusada. Confira GEMINI_API_KEY no arquivo .env."
    if any(s in t for s in ("quota", "429", "resource_exhausted", "rate")):
        return "Cota da API esgotada ou limite de uso atingido. Aguarde ou verifique o plano no AI Studio."
    if any(s in t for s in ("not found", "404", "is not supported", "model")):
        return "Modelo não encontrado ou não suportado. Confira GEMINI_MODEL no arquivo .env."
    if any(s in t for s in ("getaddrinfo", "network", "connect", "timeout", "timed out", "unreachable")):
        return "Sem conexão com o Gemini. Verifique a internet."
    return f"Falha na conexão com o Gemini ({type(erro).__name__}). Tentando de novo..."


def _segundos(time_left: str | None) -> float:
    try:
        return float((time_left or "").rstrip("s"))
    except ValueError:
        return 0.0


class Ponte:
    def __init__(self, ws: WebSocket, cfg: Config):
        self.ws = ws
        self.cfg = cfg
        self.sessao_conversa = conversas.nova_sessao()
        self.cliente = genai.Client(api_key=cfg.chave, http_options={"api_version": "v1beta"})
        self.entrada: asyncio.Queue = asyncio.Queue()
        self.saida: asyncio.Queue = asyncio.Queue()
        self.modo = "auto"
        self.handle: str | None = None
        self.reconectar = asyncio.Event()
        self.gerando = False          # a Ane está no meio de uma resposta
        self.goaway_pendente = False
        self._timer_goaway: asyncio.Task | None = None
        self.fim_fala_t: float | None = None  # quando o Gemini detectou o fim da sua fala
        self.gravacao = bytearray()           # últimos segundos do microfone (diagnóstico)
        self.texto_usuario = ""
        self.texto_ane = ""
        self.audio_no_turno = 0
        self.avatar: SessaoLiveAvatar | None = None   # avatar ao vivo (LiveAvatar), se ativo
        self._avatar_iniciando = False
        self.cerebro = (CerebroClaude(cfg.anthropic_chave, cfg.claude_modelo, cfg.claude_esforco)
                        if cfg.usar_claude() else None)
        self._consultas: dict[str, asyncio.Task] = {}   # chamadas ao Claude em andamento (por id)
        if self.cerebro:
            log.info("cérebro: Claude (%s, esforço %s); Gemini só ouve e fala", cfg.claude_modelo, cfg.claude_esforco)

    # ---------- utilitários ----------
    def _enviar(self, dados):
        self.saida.put_nowait(dados)

    def _estado(self, valor: str, **extra):
        self._enviar({"tipo": "estado", "valor": valor, **extra})

    def _descartar_audio_pendente(self):
        while not self.entrada.empty():
            self.entrada.get_nowait()

    # ---------- ciclo principal ----------
    async def rodar(self):
        self._enviar({
            "tipo": "config",
            "eco_portao": self.cfg.eco_portao,
            "eco_segurar_ms": self.cfg.eco_segurar_ms,
        })
        escritor = asyncio.create_task(self._escrever_navegador())
        leitor = asyncio.create_task(self._ler_navegador())
        try:
            await self._loop_sessoes(leitor)
        finally:
            for t in (escritor, leitor):
                t.cancel()
            await asyncio.gather(escritor, leitor, return_exceptions=True)
            if self.avatar:                       # página fechou: encerra para não gastar créditos
                await self.avatar.encerrar("USER_DISCONNECTED")
            log.info("navegador desconectado")

    # ---------- avatar ao vivo (LiveAvatar) ----------
    def _avatar_ativo(self) -> bool:
        return self.avatar is not None and self.avatar.ativa

    async def _iniciar_avatar(self):
        if self._avatar_iniciando or self._avatar_ativo() or self.cfg.provedor_ao_vivo() != "liveavatar":
            return
        self._avatar_iniciando = True
        sessao = SessaoLiveAvatar(self.cfg.liveavatar_chave, self.cfg.liveavatar_avatar,
                                  self.cfg.liveavatar_sandbox, self._evento_avatar)
        try:
            info = await sessao.iniciar()
            self.avatar = sessao
            self._enviar({"tipo": "avatar", "evento": "pronto", **info})
        except Exception as e:
            log.warning("LiveAvatar: não foi possível iniciar: %s", e)
            await sessao.encerrar("SERVER_ERROR")
            self._enviar({"tipo": "avatar", "evento": "falhou", "detalhe": str(e)[:300]})
        finally:
            self._avatar_iniciando = False

    def _evento_avatar(self, ev: dict):
        if ev.get("evento") == "encerrada":
            log.info("LiveAvatar: sessão terminou; voltando para os vídeos locais")
            self.avatar = None
        self._enviar({"tipo": "avatar", **ev})

    async def _parar_avatar(self, motivo="USER_CLOSED"):
        if self.avatar:
            avatar, self.avatar = self.avatar, None
            await avatar.encerrar(motivo)

    async def _loop_sessoes(self, leitor: asyncio.Task):
        if not self.cfg.chave:
            self._enviar({"tipo": "erro", "mensagem": "GEMINI_API_KEY não está definida no arquivo .env."})
            await leitor
            return
        falhas = 0
        while not leitor.done():
            if self._timer_goaway:
                self._timer_goaway.cancel()
                self._timer_goaway = None
            self.reconectar.clear()
            self.goaway_pendente = False
            self.gerando = False
            self._descartar_audio_pendente()
            self._estado("conectando")
            try:
                retomando = self.handle is not None
                async with self.cliente.aio.live.connect(
                    model=self.cfg.modelo, config=montar_config(self.cfg, self.handle)
                ) as sessao:
                    falhas = 0
                    log.info("sessão Gemini aberta (retomada=%s)", retomando)
                    self._estado("pronta")
                    tarefas = [
                        asyncio.create_task(self._enviar_gemini(sessao)),
                        asyncio.create_task(self._receber_gemini(sessao)),
                        asyncio.create_task(self.reconectar.wait()),
                    ]
                    feitas, _ = await asyncio.wait([*tarefas, leitor], return_when=asyncio.FIRST_COMPLETED)
                    for t in [*tarefas, *self._consultas.values()]:
                        t.cancel()
                    await asyncio.gather(*tarefas, return_exceptions=True)
                    for t in feitas:
                        if t in tarefas[:2] and not t.cancelled() and t.exception():
                            raise t.exception()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                falhas += 1
                log.warning("erro na sessão Gemini (%d): %r", falhas, e)
                if leitor.done():
                    break
                self._enviar({"tipo": "erro", "mensagem": mensagem_amigavel(e)})
                if self.handle and falhas >= 2:
                    log.warning("retomada falhou; iniciando conversa nova")
                    self.handle = None
                await asyncio.sleep(min(5.0, 0.5 * falhas))

    def _medir_entrada(self, pcm: bytes):
        """Diagnóstico: a cada 5 s, registra quanto áudio chegou do navegador e o volume máximo."""
        amostras = memoryview(pcm).cast("h") if len(pcm) % 2 == 0 else memoryview(b"")
        pico = max((abs(a) for a in amostras), default=0)
        self._diag_pico = max(getattr(self, "_diag_pico", 0), pico)
        self._diag_pedacos = getattr(self, "_diag_pedacos", 0) + 1
        agora = time.monotonic()
        if agora - getattr(self, "_diag_t", 0) >= 5:
            log.info("áudio do navegador: %d pedaços em 5 s, pico %d (de 32767)",
                     self._diag_pedacos, self._diag_pico)
            self._diag_t, self._diag_pico, self._diag_pedacos = agora, 0, 0

    # ---------- navegador ----------
    async def _escrever_navegador(self):
        while True:
            item = await self.saida.get()
            if isinstance(item, (bytes, bytearray)):
                await self.ws.send_bytes(bytes(item))
            else:
                await self.ws.send_text(json.dumps(item, ensure_ascii=False))

    async def _ler_navegador(self):
        while True:
            msg = await self.ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("bytes") is not None:
                self._medir_entrada(msg["bytes"])
                self.gravacao.extend(msg["bytes"])
                if len(self.gravacao) > MAX_GRAVACAO:
                    del self.gravacao[: len(self.gravacao) - MAX_GRAVACAO]
                if self.entrada.qsize() >= MAX_FILA_ENTRADA:
                    self.entrada.get_nowait()
                self.entrada.put_nowait(("audio", msg["bytes"]))
                continue
            try:
                dados = json.loads(msg.get("text") or "{}")
            except json.JSONDecodeError:
                continue
            tipo = dados.get("tipo")
            if tipo in ("ptt_fim", "fim_audio"):
                if tipo == "ptt_fim":
                    salvar_wav(PASTA_LOGS / "ultima_fala.wav", bytes(self.gravacao))
                self.entrada.put_nowait((tipo,))
            elif tipo == "modo" and dados.get("valor") in ("auto", "ptt"):
                self.modo = dados["valor"]
                log.info("modo: %s", "apertar espaço" if self.modo == "ptt" else "fala automática")
            elif tipo == "reiniciar":
                log.info("conversa reiniciada pelo usuário")
                self.handle = None
                if self.cerebro:
                    self.cerebro.reiniciar()     # relê persona.md e esquece a conversa
                self.reconectar.set()
                if self._avatar_ativo():
                    asyncio.create_task(self.avatar.interromper())
            elif tipo == "interromper":          # ex.: apertou espaço enquanto ela falava
                if self._avatar_ativo():
                    asyncio.create_task(self.avatar.interromper())
            elif tipo == "avatar_iniciar":
                asyncio.create_task(self._iniciar_avatar())
            elif tipo == "avatar_parar":         # a página não conseguiu mostrar o vídeo
                asyncio.create_task(self._parar_avatar(dados.get("motivo") or "USER_CLOSED"))
            elif tipo == "latencia":
                log.info("latência total no navegador: %s ms", dados.get("ms"))
            elif tipo == "diag":
                # o relatório periódico (a cada 5 s, tem "mic_max") só no modo detalhado: senão enche o log
                nivel = logging.DEBUG if "mic_max" in dados else logging.INFO
                log.log(nivel, "diagnóstico do navegador: %s", json.dumps(dados, ensure_ascii=False))

    # ---------- Gemini ----------
    async def _enviar_gemini(self, sessao):
        while True:
            item = await self.entrada.get()
            tipo = item[0]
            if tipo == "audio":
                await sessao.send_realtime_input(audio=types.Blob(data=item[1], mime_type=MIME_ENTRADA))
            elif tipo == "ptt_fim":
                # Soltou o espaço: um pouco de silêncio + fim do fluxo => ela responde na hora.
                for _ in range(10):
                    await sessao.send_realtime_input(audio=types.Blob(data=SILENCIO_32MS, mime_type=MIME_ENTRADA))
                await sessao.send_realtime_input(audio_stream_end=True)
            elif tipo == "fim_audio":
                await sessao.send_realtime_input(audio_stream_end=True)

    # ---------- Claude (cérebro) ----------
    def _consultar_claude(self, sessao, chamada):
        """Roda em paralelo para não travar o recebimento (interrupções continuam funcionando)."""
        if chamada.name != FERRAMENTA or not self.cerebro:
            return
        id_ = chamada.id or ""
        # guarda a transcrição AGORA: o Gemini fecha o turno logo depois e ela seria apagada
        tarefa = asyncio.create_task(self._responder_claude(sessao, chamada, self.texto_usuario.strip()))
        self._consultas[id_] = tarefa
        tarefa.add_done_callback(lambda _t: self._consultas.pop(id_, None))

    async def _responder_claude(self, sessao, chamada, transcrito: str):
        entendido = str((chamada.args or {}).get("fala") or "").strip()
        # A transcrição do áudio é a fonte principal; o entendimento do Gemini ajuda quando ela falha.
        fala = transcrito or entendido
        if transcrito and entendido and entendido.lower() != transcrito.lower():
            fala = f"{transcrito}\n(outra leitura do mesmo áudio: {entendido})"
        try:
            texto = await self.cerebro.responder(fala)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("erro ao consultar o Claude: %r", e)
            self._enviar({"tipo": "erro", "mensagem": mensagem_amigavel_claude(e)})
            texto = "Desculpe, tive um probleminha de conexão. Pode repetir, por favor?"
        try:
            await sessao.send_tool_response(function_responses=[types.FunctionResponse(
                id=chamada.id, name=chamada.name, response={"texto": texto})])
        except Exception as e:                  # sessão reconectou/reiniciou no meio da consulta
            log.info("resposta do Claude descartada (sessão mudou): %r", e)

    async def _reconectar_em(self, segundos: float):
        await asyncio.sleep(segundos)
        self.reconectar.set()

    async def _receber_gemini(self, sessao):
        while True:
            recebeu = False
            async for msg in sessao.receive():  # termina a cada turno completo
                recebeu = True
                upd = msg.session_resumption_update
                if upd and upd.resumable and upd.new_handle:
                    self.handle = upd.new_handle

                if msg.go_away is not None:
                    restante = _segundos(msg.go_away.time_left)
                    log.info("GoAway: conexão encerra em %.1f s", restante)
                    self.goaway_pendente = True
                    if not self.gerando:
                        self.reconectar.set()
                    else:  # deixa ela terminar a frase, mas reconecta antes do prazo
                        self._timer_goaway = asyncio.create_task(self._reconectar_em(max(0.0, restante - 2.0)))

                va = msg.voice_activity
                if va and va.voice_activity_type:
                    if va.voice_activity_type == types.VoiceActivityType.ACTIVITY_START:
                        self.fim_fala_t = None
                        log.info("Gemini: detectou início da sua fala")
                        self._enviar({"tipo": "voz", "valor": "inicio"})
                        if self._avatar_ativo():
                            await self.avatar.ouvindo(True)     # avatar fica com cara de quem ouve
                    elif va.voice_activity_type == types.VoiceActivityType.ACTIVITY_END:
                        self.fim_fala_t = time.monotonic()
                        log.info("Gemini: detectou fim da sua fala")
                        salvar_wav(PASTA_LOGS / "ultima_fala.wav", bytes(self.gravacao))
                        self._enviar({"tipo": "voz", "valor": "fim"})
                        if self._avatar_ativo():
                            await self.avatar.ouvindo(False)

                if msg.tool_call and msg.tool_call.function_calls:
                    for chamada in msg.tool_call.function_calls:
                        self._consultar_claude(sessao, chamada)
                if msg.tool_call_cancellation and msg.tool_call_cancellation.ids:
                    for id_ in msg.tool_call_cancellation.ids:      # você interrompeu antes da resposta
                        tarefa = self._consultas.pop(id_, None)
                        if tarefa:
                            tarefa.cancel()
                            log.info("consulta ao Claude cancelada (interrupção)")

                sc = msg.server_content
                if not sc:
                    continue
                if sc.interrupted:
                    self.gerando = False
                    self._enviar({"tipo": "interrompida"})
                    if self._avatar_ativo():
                        await self.avatar.interromper()
                if sc.input_transcription and sc.input_transcription.text:
                    self.texto_usuario += sc.input_transcription.text
                    self._enviar({"tipo": "transcricao", "quem": "voce", "texto": sc.input_transcription.text})
                if sc.model_turn:
                    for parte in sc.model_turn.parts or []:
                        if parte.inline_data and parte.inline_data.data:
                            self.audio_no_turno += len(parte.inline_data.data)
                            if self.fim_fala_t is not None:
                                log.info("resposta do Gemini: %.0f ms após o fim da fala",
                                         (time.monotonic() - self.fim_fala_t) * 1000)
                                self.fim_fala_t = None
                            self.gerando = True
                            if self._avatar_ativo():
                                # avatar ao vivo: a voz vai para o LiveAvatar, que devolve vídeo + som juntos
                                await self.avatar.falar(parte.inline_data.data)
                            else:
                                self._enviar(parte.inline_data.data)
                if sc.output_transcription and sc.output_transcription.text:
                    self.texto_ane += sc.output_transcription.text
                    self._enviar({"tipo": "transcricao", "quem": "ane", "texto": sc.output_transcription.text})
                if (sc.generation_complete or sc.turn_complete) and self._avatar_ativo():
                    await self.avatar.fim_fala()                # fecha a fala (se houver uma aberta)
                if sc.turn_complete and self._consultas and not self.audio_no_turno:
                    # Turno que só chamou o Claude: a fala vem no próximo turno. Não avisa a página
                    # (ela continua "pensando") nem conta como "encerrou sem responder".
                    log.info("turno: você=%r | consultando o Claude...", self.texto_usuario.strip())
                    asyncio.create_task(conversas.registrar(self.sessao_conversa, "pessoa", self.texto_usuario))
                    self.texto_usuario = ""
                elif sc.turn_complete:
                    log.info("turno: você=%r | Ane=%r | áudio=%.1f s | motivo=%s",
                             self.texto_usuario.strip(), self.texto_ane.strip(),
                             self.audio_no_turno / 48000, sc.turn_complete_reason)
                    asyncio.create_task(conversas.registrar(self.sessao_conversa, "pessoa", self.texto_usuario))
                    asyncio.create_task(conversas.registrar(self.sessao_conversa, "ane", self.texto_ane))
                    if not self.audio_no_turno:
                        log.warning("o Gemini encerrou o turno SEM responder")
                    self.texto_usuario = self.texto_ane = ""
                    self.audio_no_turno = 0
                    self.gerando = False
                    self._enviar({"tipo": "turno_fim"})
                    if self.goaway_pendente:
                        self.reconectar.set()
            if not recebeu:
                raise ConnectionError("a conexão com o Gemini foi encerrada")
