"""
Etapa 1 — teste mínimo no terminal: você fala no microfone e a Ane responde por voz.

Uso:
    python teste_terminal.py              # caixa de som: microfone fica mudo enquanto ela fala
    python teste_terminal.py --fone       # fone de ouvido: microfone sempre aberto (permite interromper)
    python teste_terminal.py --dispositivos   # lista microfones e saídas de áudio

Formatos (documentação Gemini Live API):
    entrada: PCM 16 bits, mono, 16 kHz  -> mime "audio/pcm;rate=16000"
    saída:   PCM 16 bits, mono, 24 kHz
"""

import argparse
import asyncio
import os
import sys
import threading
import time

import numpy as np
import sounddevice as sd
from dotenv import load_dotenv
from google import genai
from google.genai import types

TAXA_ENTRADA = 16000
TAXA_SAIDA = 24000
BLOCO_MIC = 512          # ~32 ms por pacote enviado
LIMIAR_VOZ = 500         # RMS (int16) para considerar "estou falando" (só para medir latência)
CAUDA_MUDO_S = 0.4       # modo caixa de som: segue mudo um pouco após ela terminar (eco da sala)

INSTRUCAO_PROVISORIA = (
    "Você é a Ane, assistente virtual da Alle Energia. "
    "Fale sempre e somente em português do Brasil, com sotaque brasileiro natural. "
    "Seja calorosa e responda em no máximo duas ou três frases curtas."
)


class Alto_falante:
    """Fila de áudio de saída tocada por um callback do PortAudio; pode ser esvaziada na hora."""

    def __init__(self, dispositivo=None):
        self._buf = bytearray()
        self._trava = threading.Lock()
        self.ultimo_som = 0.0
        self._stream = sd.RawOutputStream(
            samplerate=TAXA_SAIDA, channels=1, dtype="int16",
            blocksize=0, latency="low", device=dispositivo, callback=self._callback,
        )

    def _callback(self, saida, frames, _tempo, _status):
        n = frames * 2
        with self._trava:
            pedaco = bytes(self._buf[:n])
            del self._buf[:n]
        if pedaco:
            self.ultimo_som = time.monotonic()
        saida[: len(pedaco)] = pedaco
        if len(pedaco) < n:
            saida[len(pedaco):] = b"\x00" * (n - len(pedaco))

    def tocar(self, dados: bytes):
        with self._trava:
            self._buf.extend(dados)

    def limpar(self):
        with self._trava:
            self._buf.clear()

    def falando(self) -> bool:
        with self._trava:
            tem = len(self._buf) > 0
        return tem or (time.monotonic() - self.ultimo_som) < CAUDA_MUDO_S

    def __enter__(self):
        self._stream.start()
        return self

    def __exit__(self, *a):
        self._stream.stop()
        self._stream.close()


async def main(args):
    load_dotenv()
    chave = os.getenv("GEMINI_API_KEY")
    if not chave:
        sys.exit("ERRO: defina GEMINI_API_KEY no arquivo .env (veja .env.example).")
    modelo = os.getenv("GEMINI_MODEL", "gemini-3.8-live")
    voz = os.getenv("GEMINI_VOZ", "Kore")

    client = genai.Client(api_key=chave, http_options={"api_version": "v1beta"})
    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voz)
            )
        ),
        system_instruction=INSTRUCAO_PROVISORIA,
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )

    loop = asyncio.get_running_loop()
    fila_mic: asyncio.Queue[bytes] = asyncio.Queue(maxsize=200)
    estado = {"ultima_voz": 0.0, "primeiro_audio_do_turno": True}

    def callback_mic(dados, _frames, _tempo, _status):
        bruto = bytes(dados)
        amostras = np.frombuffer(bruto, dtype=np.int16).astype(np.float32)
        if amostras.size and np.sqrt(np.mean(amostras ** 2)) > LIMIAR_VOZ:
            estado["ultima_voz"] = time.monotonic()
        loop.call_soon_threadsafe(_enfileirar, bruto)

    def _enfileirar(bruto):
        if fila_mic.full():  # rede lenta: descarta o mais antigo para não acumular atraso
            fila_mic.get_nowait()
        fila_mic.put_nowait(bruto)

    print(f"Conectando ao modelo {modelo} (voz {voz})...")
    with Alto_falante(args.saida) as alto, sd.RawInputStream(
        samplerate=TAXA_ENTRADA, channels=1, dtype="int16", blocksize=BLOCO_MIC,
        latency="low", device=args.microfone, callback=callback_mic,
    ):
        async with client.aio.live.connect(model=modelo, config=config) as sessao:
            modo = "fone (microfone sempre aberto)" if args.fone else "caixa de som (microfone mudo enquanto ela fala)"
            print(f"Conectado. Modo: {modo}. Pode falar! Ctrl+C para sair.\n")

            async def enviar():
                while True:
                    bloco = await fila_mic.get()
                    if not args.fone and alto.falando():
                        # Sem cancelamento de eco no terminal: manda silêncio para ela não se ouvir.
                        bloco = b"\x00" * len(bloco)
                    await sessao.send_realtime_input(
                        audio=types.Blob(data=bloco, mime_type=f"audio/pcm;rate={TAXA_ENTRADA}")
                    )

            async def receber():
                fala_usuario, fala_ane = [], []
                while True:  # session.receive() termina a cada turno; repetimos
                    async for msg in sessao.receive():
                        if msg.go_away is not None:
                            print(f"\n[aviso] servidor vai encerrar a conexão em {msg.go_away.time_left}")
                        sc = msg.server_content
                        if not sc:
                            continue
                        if sc.interrupted:
                            alto.limpar()
                            print("\n[interrompida — ouvindo]")
                        if sc.input_transcription and sc.input_transcription.text:
                            fala_usuario.append(sc.input_transcription.text)
                        if sc.model_turn:
                            for parte in sc.model_turn.parts or []:
                                if parte.inline_data and parte.inline_data.data:
                                    if estado["primeiro_audio_do_turno"]:
                                        estado["primeiro_audio_do_turno"] = False
                                        lat = (time.monotonic() - estado["ultima_voz"]) * 1000
                                        if fala_usuario:
                                            print(f"Você: {''.join(fala_usuario).strip()}")
                                            fala_usuario.clear()
                                        print(f"   [latência ~{lat:.0f} ms desde o fim da sua fala]")
                                    alto.tocar(parte.inline_data.data)
                        if sc.output_transcription and sc.output_transcription.text:
                            fala_ane.append(sc.output_transcription.text)
                        if sc.turn_complete:
                            if fala_ane:
                                print(f"Ane: {''.join(fala_ane).strip()}\n")
                                fala_ane.clear()
                            estado["primeiro_audio_do_turno"] = True

            await asyncio.gather(enviar(), receber())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Teste da Ane no terminal")
    p.add_argument("--fone", action="store_true", help="usando fone: microfone sempre aberto")
    p.add_argument("--dispositivos", action="store_true", help="lista os dispositivos de áudio e sai")
    p.add_argument("--microfone", type=int, default=None, help="índice do microfone (veja --dispositivos)")
    p.add_argument("--saida", type=int, default=None, help="índice da saída de áudio (veja --dispositivos)")
    a = p.parse_args()
    if a.dispositivos:
        print(sd.query_devices())
        sys.exit(0)
    try:
        asyncio.run(main(a))
    except KeyboardInterrupt:
        print("\nAté logo!")
