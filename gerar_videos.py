"""
Gera os vídeos animados da Ane a partir da foto (assets/ane.png), com o modelo de vídeo do Gemini.

Uso:
    python gerar_videos.py ociosa            # gera só um
    python gerar_videos.py ociosa ouvindo falando

Custo aproximado (dez/2026, gemini-omni-1.2-flash, 720p): ~US$ 0,07 por segundo => ~US$ 0,56 por vídeo de 8 s.
Requer faturamento ativo na conta do Google AI Studio.

Como funciona:
1. Recorta a foto em 9:16 sobre fundo verde (chroma key) e usa como primeiro E último quadro
   (o vídeo termina igual ao começo: o laço não tem emenda e as trocas entre estados ficam suaves).
2. Salva o vídeo original em assets/brutos/<estado>.mp4.
3. Com ffmpeg, remove o fundo verde e o áudio, gerando assets/<estado>.webm com transparência.
"""

import base64
import io
import os
import subprocess
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from PIL import Image

RAIZ = Path(__file__).resolve().parent
ASSETS = RAIZ / "assets"
BRUTOS = ASSETS / "brutos"
load_dotenv(RAIZ / ".env")

MODELO_VIDEO = os.getenv("GEMINI_MODELO_VIDEO", "gemini-omni-1.2-flash")
VERDE = (0, 177, 64)          # verde chroma key
TAM = (720, 1280)             # 9:16
CORTE_X = (261, 1020)         # faixa horizontal da foto 1080x1350 usada no recorte 9:16 (centrada no rosto)

BASE = (
    "Locked-off static camera, medium close-up portrait of the woman in the image. "
    "She stays centered, in exactly the same position, size and framing for the whole video; no zoom, no camera move. "
    "The background is a plain, perfectly uniform solid chroma-key green that never changes, with no shadows or objects. "
    "Photorealistic, natural and subtle motion only. Her hair, glasses and purple Alle Energia t-shirt stay the same. "
    "The video ends on exactly the same pose and expression as the first frame, so it loops seamlessly. "
)
PROMPTS = {
    "ociosa": BASE + (
        "She waits calmly and friendly, looking into the camera with a gentle closed-mouth smile, "
        "breathing naturally, blinking a few times, with very slight head movement. Silent: no speech, no music."
    ),
    "ouvindo": BASE + (
        "She listens attentively to a person talking to her from in front of the camera: eyes on the camera, "
        "interested expression, nods gently twice, slight head tilt, small engaged smile, natural blinks. "
        "Her mouth stays closed. Silent: no speech, no music."
    ),
    "falando": BASE + (
        "She talks to the camera in a warm, confident and friendly way, like explaining something to a colleague: "
        "mouth moving naturally as if speaking Brazilian Portuguese, expressive eyebrows, small natural head movements "
        "and smiles between phrases. No music."
    ),
}


def quadro_inicial() -> bytes:
    foto = Image.open(ASSETS / "ane.png").convert("RGBA")
    recorte = foto.crop((CORTE_X[0], 0, CORTE_X[1], foto.height))
    fundo = Image.new("RGBA", recorte.size, VERDE + (255,))
    fundo.alpha_composite(recorte)
    imagem = fundo.convert("RGB").resize(TAM, Image.LANCZOS)
    BRUTOS.mkdir(parents=True, exist_ok=True)
    imagem.save(BRUTOS / "quadro_inicial.jpg", quality=95)
    buf = io.BytesIO()
    imagem.save(buf, "JPEG", quality=95)
    return buf.getvalue()


STATUS_PT = {
    "queued": "na fila", "in_progress": "gerando", "completed": "concluído", "failed": "falhou",
    "cancelled": "cancelado", "incomplete": "incompleto", "budget_exceeded": "orçamento excedido",
}


def gerar(client, estado: str, quadro_b64: str) -> Path:
    """Pede o vídeo em segundo plano e acompanha o status. O id fica salvo em brutos/<estado>.id:
    se o script for interrompido, rodar de novo retoma a MESMA geração (não paga duas vezes)."""
    arq_id = BRUTOS / f"{estado}.id"
    t0 = time.time()
    if arq_id.exists():
        id_ = arq_id.read_text().strip()
        print(f"[{estado}] retomando geração já pedida: {id_}", flush=True)
    else:
        imagem = {"type": "image", "data": quadro_b64, "mime_type": "image/jpeg"}
        pedido = client.interactions.create(
            model=MODELO_VIDEO,
            input=[imagem, imagem, {"type": "text", "text": PROMPTS[estado]}],
            response_format={"type": "video", "aspect_ratio": "9:16", "resolution": "720p", "duration": "8s"},
            background=True,
            timeout=120,
        )
        id_ = pedido.id
        arq_id.write_text(id_)
        print(f"[{estado}] pedido enviado ({MODELO_VIDEO}), id {id_}", flush=True)

    while True:
        interacao = client.interactions.get(id_, timeout=120)
        status = interacao.status
        minutos, segundos = divmod(int(time.time() - t0), 60)
        print(f"[{estado}] {minutos:02d}:{segundos:02d}  status: {STATUS_PT.get(status, status)}", flush=True)
        if status == "completed":
            break
        if status in ("failed", "cancelled", "incomplete", "budget_exceeded"):
            arq_id.unlink(missing_ok=True)
            erros = "; ".join(f"{e.code}: {e.message}" for e in (interacao.errors or [])) or "sem detalhes"
            dica = ""
            if "RESOURCE_EXHAUSTED" in erros:
                dica = ("\nDica: este modelo de vídeo só funciona no plano PAGO da API. Ative o faturamento do projeto "
                        "da chave em https://aistudio.google.com (Configurações > Faturamento) ou aguarde a cota renovar.")
            sys.exit(f"[{estado}] a geração terminou com status '{status}': {erros}{dica}")
        time.sleep(15)

    dados = interacao.output_video.data
    if isinstance(dados, str):
        dados = base64.b64decode(dados)
    destino = BRUTOS / f"{estado}.mp4"
    destino.write_bytes(dados)
    arq_id.unlink(missing_ok=True)
    print(f"[{estado}] pronto em {time.time() - t0:.0f} s -> {destino.relative_to(RAIZ)}", flush=True)
    return destino


def remover_fundo(bruto: Path, estado: str) -> Path:
    """Chroma key + remoção de reflexo verde + WebM VP9 com canal alfa (sem áudio)."""
    destino = ASSETS / f"{estado}.webm"
    cor = "0x{:02X}{:02X}{:02X}".format(*VERDE)
    filtro = f"chromakey={cor}:0.13:0.08,despill=type=green:mix=0.6:expand=0.1,format=yuva420p"
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(bruto), "-an", "-vf", filtro,
        "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "2.5M", "-auto-alt-ref", "0",
        str(destino),
    ], check=True)
    print(f"[{estado}] fundo removido -> {destino.relative_to(RAIZ)}")
    return destino


def main():
    estados = sys.argv[1:] or list(PROMPTS)
    invalidos = [e for e in estados if e not in PROMPTS]
    if invalidos:
        sys.exit(f"Estados inválidos: {invalidos}. Use: {', '.join(PROMPTS)}")
    chave = os.getenv("GEMINI_API_KEY")
    if not chave:
        sys.exit("Defina GEMINI_API_KEY no .env")
    client = genai.Client(api_key=chave, http_options={"api_version": "v1beta"})
    quadro_b64 = base64.b64encode(quadro_inicial()).decode()
    for estado in estados:
        bruto = BRUTOS / f"{estado}.mp4"
        if not bruto.exists():
            gerar(client, estado, quadro_b64)
        else:
            print(f"[{estado}] usando vídeo já gerado ({bruto.relative_to(RAIZ)}); apague-o para gerar de novo")
        remover_fundo(bruto, estado)


if __name__ == "__main__":
    main()
