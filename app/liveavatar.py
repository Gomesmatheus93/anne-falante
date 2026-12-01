"""
Avatar ao vivo com boca sincronizada: HeyGen LiveAvatar, modo LITE ("traga seu próprio áudio").

O servidor manda a voz do Gemini (PCM 16 bits, 24 kHz, mono — exatamente o formato do LiveAvatar)
por WebSocket; o LiveAvatar gera o vídeo da avatar falando e entrega vídeo + áudio sincronizados
numa sala LiveKit, onde a página entra só para assistir.

Referências: https://docs.liveavatar.com (LITE mode: lifecycle, events) e o exemplo oficial
heygen-com/liveavatar-starter-livekit-agent-python (src/avatar_ws.py).
Cuidados do guia oficial: esperar "connected" antes de qualquer comando (antes disso é descartado
em silêncio); mesmo event_id em todos os pedaços de uma fala; agent.speak_end ao terminar;
na interrupção, parar de mandar o resto do áudio; keep-alive a cada 2-3 min; encerrar a sessão
ao sair (senão gasta créditos até o tempo limite de 5 min).
"""

import asyncio
import base64
import json
import logging
import urllib.error
import urllib.request
import uuid

import websockets

log = logging.getLogger("ane.liveavatar")

API = "https://api.liveavatar.com"
BYTES_POR_SEG = 24000 * 2
PRIMEIRO_PEDACO = int(BYTES_POR_SEG * 0.4)   # 400 ms: começa a falar rápido
PEDACO = BYTES_POR_SEG                         # depois, pedaços de 1 s (recomendação oficial)
KEEP_ALIVE_S = 120


def _http(metodo: str, caminho: str, corpo: dict | None, cabecalhos: dict) -> dict:
    req = urllib.request.Request(
        API + caminho, method=metodo,
        data=json.dumps(corpo).encode() if corpo is not None else None,
        # User-Agent próprio: o Cloudflare da API recusa o padrão "Python-urllib" (erro 1010).
        headers={"Content-Type": "application/json", "User-Agent": "ane-ao-vivo/1.0", **cabecalhos},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            texto = r.read().decode()
            return json.loads(texto) if texto else {}
    except urllib.error.HTTPError as e:
        detalhe = e.read().decode(errors="replace")[:400]
        raise RuntimeError(f"LiveAvatar respondeu {e.code} em {caminho}: {detalhe}") from e


class SessaoLiveAvatar:
    def __init__(self, chave: str, avatar_id: str, sandbox: bool, ao_evento):
        self.chave = chave
        self.avatar_id = avatar_id
        self.sandbox = sandbox
        self.ao_evento = ao_evento          # callback(dict) -> avisa a página (estado, fala, erro)
        self.session_id = None
        self.ws = None
        self.ativa = False
        self._conectada = asyncio.Event()
        self._tarefas: list[asyncio.Task] = []
        self._trava = asyncio.Lock()
        self._buf = bytearray()
        self._fala_id = None                # event_id da fala em andamento
        self._primeiro = True
        self._encerrada = False

    # ---------- ciclo de vida ----------
    async def iniciar(self) -> dict:
        corpo = {
            "mode": "LITE",
            "avatar_id": self.avatar_id,
            "is_sandbox": self.sandbox,
            "video_settings": {"quality": "high", "encoding": "H264"},
        }
        token = await asyncio.to_thread(_http, "POST", "/v1/sessions/token", corpo, {"X-API-KEY": self.chave})
        dados = token.get("data") or {}
        self.session_id = dados["session_id"]
        inicio = await asyncio.to_thread(
            _http, "POST", "/v1/sessions/start", {}, {"Authorization": f"Bearer {dados['session_token']}"})
        sessao = inicio.get("data") or {}
        ws_url = sessao.get("ws_url")
        if not ws_url:
            raise RuntimeError("LiveAvatar não devolveu ws_url (o modo LITE está habilitado nesta conta?)")

        # ping_interval=None: o exemplo oficial desliga o ping do WebSocket (o servidor deles
        # às vezes atrasa o pong sob carga e a conexão cairia à toa).
        self.ws = await websockets.connect(ws_url, ping_interval=None, max_size=None)
        self._tarefas.append(asyncio.create_task(self._ler()))
        try:
            await asyncio.wait_for(self._conectada.wait(), timeout=20)
        except asyncio.TimeoutError:
            raise RuntimeError("LiveAvatar não confirmou a conexão (session.state_updated=connected)")
        self.ativa = True
        self._tarefas.append(asyncio.create_task(self._manter_viva()))
        log.info("LiveAvatar conectado (sessão %s, sandbox=%s)", self.session_id, self.sandbox)
        return {
            "livekit_url": sessao["livekit_url"],
            "livekit_token": sessao["livekit_client_token"],
            "duracao_max": sessao.get("max_session_duration"),
        }

    async def encerrar(self, motivo: str = "USER_CLOSED"):
        if self._encerrada:
            return
        self._encerrada = True
        self.ativa = False
        for t in self._tarefas:
            t.cancel()
        if self.session_id:
            try:
                await asyncio.to_thread(_http, "POST", "/v1/sessions/stop",
                                        {"session_id": self.session_id, "reason": motivo},
                                        {"X-API-KEY": self.chave})
                log.info("LiveAvatar: sessão %s encerrada (%s)", self.session_id, motivo)
            except Exception as e:
                log.warning("LiveAvatar: falha ao encerrar sessão: %s", e)
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass

    async def _manter_viva(self):
        while True:
            await asyncio.sleep(KEEP_ALIVE_S)
            await self._enviar({"type": "session.keep_alive", "event_id": f"keepalive-{uuid.uuid4()}"})

    async def _ler(self):
        try:
            async for bruto in self.ws:
                try:
                    ev = json.loads(bruto)
                except (TypeError, json.JSONDecodeError):
                    continue
                tipo = ev.get("type")
                if tipo == "session.state_updated":
                    estado = ev.get("state")
                    log.info("LiveAvatar: sessão %s", estado)
                    if estado == "connected":
                        self._conectada.set()
                    elif estado in ("disconnected", "closed", "closing"):
                        break
                elif tipo == "agent.speak_started":
                    self.ao_evento({"evento": "fala_inicio"})
                elif tipo in ("agent.speak_ended", "agent.speak_interrupted"):
                    self.ao_evento({"evento": "fala_fim"})
                elif tipo == "error":
                    erro = ev.get("error") or {}
                    log.warning("LiveAvatar erro: %s", erro)
                    self.ao_evento({"evento": "erro", "detalhe": erro.get("message") or str(erro)})
                elif tipo == "warning":
                    log.info("LiveAvatar aviso: %s", ev.get("warning"))
        except Exception as e:
            log.warning("LiveAvatar: conexão caiu: %r", e)
        finally:
            if not self._encerrada:
                self.ativa = False
                self.ao_evento({"evento": "encerrada"})

    async def _enviar(self, msg: dict):
        if self.ws is None:
            return
        try:
            await self.ws.send(json.dumps(msg))
        except Exception as e:
            log.warning("LiveAvatar: falha ao enviar %s: %r", msg.get("type"), e)
            self.ativa = False

    # ---------- fala ----------
    async def falar(self, pcm24k: bytes):
        """Pedaço de voz do Gemini. Junta em pedaços (400 ms o 1º, depois 1 s) com o mesmo event_id."""
        if not self.ativa:
            return
        async with self._trava:
            if self._fala_id is None:
                self._fala_id = str(uuid.uuid4())
                self._primeiro = True
                self._buf.clear()
            self._buf.extend(pcm24k)
            alvo = PRIMEIRO_PEDACO if self._primeiro else PEDACO
            while len(self._buf) >= alvo:
                pedaco = bytes(self._buf[:alvo])
                del self._buf[:alvo]
                await self._enviar({"type": "agent.speak", "event_id": self._fala_id,
                                    "audio": base64.b64encode(pedaco).decode("ascii")})
                self._primeiro = False
                alvo = PEDACO

    async def fim_fala(self):
        """Fim da resposta: manda o resto e fecha a fala (obrigatório para ela voltar ao repouso)."""
        if not self.ativa:
            return
        async with self._trava:
            if self._fala_id is None:
                return
            if self._buf:
                await self._enviar({"type": "agent.speak", "event_id": self._fala_id,
                                    "audio": base64.b64encode(bytes(self._buf)).decode("ascii")})
                self._buf.clear()
            await self._enviar({"type": "agent.speak_end", "event_id": self._fala_id})
            self._fala_id = None

    async def interromper(self):
        """Alguém falou por cima: descarta o que ainda não foi enviado e para a avatar na hora."""
        if not self.ativa:
            return
        async with self._trava:
            self._buf.clear()
            self._fala_id = None
            await self._enviar({"type": "agent.interrupt"})

    async def ouvindo(self, sim: bool):
        """Postura de quem está ouvindo (acena, olha) enquanto a pessoa fala."""
        if not self.ativa or self._fala_id is not None:
            return
        tipo = "agent.start_listening" if sim else "agent.stop_listening"
        await self._enviar({"type": tipo, "event_id": str(uuid.uuid4())})
