"""
Gera o vídeo de ENTRADA da Ane: escritório vazio -> Ane entra pela direita -> termina exatamente no quadro final.

Uso:
    .venv/bin/python gerar_entrada.py            # faz as etapas que faltam
    (apague um arquivo em assets/brutos/entrada_* para refazer aquela etapa)

Etapas (cada uma pula se o arquivo já existir):
1. entrada_final_169.png  - o quadro final (3:2) estendido para 16:9 pelas laterais; o centro é o original, intacto.
2. entrada_vazio_169.png  - o mesmo quadro, mesma câmera, sem a Ane (escritório vazio).
3. entrada.mp4            - vídeo 16:9 de 8 s: primeiro quadro = vazio, último quadro = final.
4. entrada_final.mp4      - o mesmo, com o último quadro trocado pelo quadro final exato e 0,5 s de pausa nele.
"""

import base64
import io
import os
import subprocess
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types
from PIL import Image

RAIZ = Path(__file__).resolve().parent
BRUTOS = RAIZ / "assets" / "brutos"
load_dotenv(RAIZ / ".env")

MODELO_IMAGEM = os.getenv("GEMINI_MODELO_IMAGEM", "gemini-3-pro-image")
MODELO_VIDEO = os.getenv("GEMINI_MODELO_VIDEO", "gemini-omni-1.2-flash")
FINAL = BRUTOS / "entrada_quadro_final.png"
FINAL_169 = BRUTOS / "entrada_final_169.png"
VAZIO_169 = BRUTOS / "entrada_vazio_169.png"
VIDEO = BRUTOS / "entrada.mp4"
VIDEO_FINAL = BRUTOS / "entrada_final.mp4"
TAM = (1280, 720)

PROMPT_VIDEO = (
    "Locked-off static camera, photorealistic, natural daylight. A bright modern corporate office: floor-to-ceiling "
    "windows with city buildings behind, white desks with black monitors, black office chairs, green plants, white "
    "ceiling with LED light panels, a glass partition on the left. "
    "The video starts with the office EMPTY, exactly as the first image. Then a young Brazilian woman walks in from "
    "the RIGHT edge of the frame with confident, friendly steps, crosses to the center and stops facing the camera, "
    "ending EXACTLY on the last image: same pose, position, framing and expression (chest-up, centered, warm smile, "
    "looking into the camera). "
    "She is the woman of the last image and must look identical in every frame: about 30, light-brown skin, brown "
    "eyes, wide friendly smile showing teeth; long, voluminous, wavy dark-brown hair with caramel highlights, parted in "
    "the middle, falling over her shoulders; thin black rectangular glasses; dark eggplant-purple crew-neck short-sleeve "
    "t-shirt with orange trim on the sleeves and the white 'alle energia' logo with a white and orange lightning bolt "
    "on the chest; thin gold necklace; high-waisted black trousers with a black belt with a silver buckle. "
    "Natural walk, hair swaying slightly, arms moving naturally; at the end she settles, smiles and looks into the "
    "camera. No other people, no text, no camera movement, no zoom, no cuts. Silent: no speech, no music."
)


def b64(caminho: Path) -> str:
    return base64.b64encode(caminho.read_bytes()).decode()


def gerar_imagem(client, entradas: list, prompt: str) -> Image.Image:
    resp = client.models.generate_content(
        model=MODELO_IMAGEM,
        contents=[*entradas, prompt],
        config=types.GenerateContentConfig(
            response_modalities=["IMAGE"],
            image_config=types.ImageConfig(aspect_ratio="16:9"),
        ),
    )
    for parte in resp.candidates[0].content.parts:
        if parte.inline_data and parte.inline_data.data:
            return Image.open(io.BytesIO(parte.inline_data.data)).convert("RGB")
    raise SystemExit(f"O modelo de imagem não devolveu imagem: {resp.text!r}")


def etapa_final_169(client):
    original = Image.open(FINAL).convert("RGB")
    print(f"[1] estendendo o quadro final para 16:9 ({MODELO_IMAGEM})...", flush=True)
    estendida = gerar_imagem(client, [original], (
        "Outpaint this photo to a 16:9 frame: keep the whole original photo unchanged in the center at the same "
        "scale and only continue the office naturally on the left and right sides (glass partition and plants on "
        "the left, desks, chairs and windows on the right). Do not change the woman, her pose or the lighting."
    ))
    # Monta: fundo estendido + original exato no centro, na mesma escala.
    larg = round(original.height * 16 / 9)
    tela = estendida.resize((larg, original.height), Image.LANCZOS)
    x = (larg - original.width) // 2
    tela.paste(original, (x, 0))
    tela.resize(TAM, Image.LANCZOS).save(FINAL_169)
    print(f"    -> {FINAL_169.relative_to(RAIZ)}")


def etapa_vazio(client):
    print(f"[2] gerando o escritório vazio ({MODELO_IMAGEM})...", flush=True)
    final = Image.open(FINAL_169)
    vazio = gerar_imagem(client, [final], (
        "The exact same photo, same camera position, framing, lens and lighting, but with the woman completely "
        "removed: show the empty office that was behind her (windows with city buildings, desks, monitors, chairs, "
        "plants). Nothing else changes. No people, no text."
    ))
    vazio.resize(TAM, Image.LANCZOS).save(VAZIO_169)
    print(f"    -> {VAZIO_169.relative_to(RAIZ)}")


def jpeg_b64(caminho: Path) -> str:
    buf = io.BytesIO()
    Image.open(caminho).convert("RGB").save(buf, "JPEG", quality=95)
    return base64.b64encode(buf.getvalue()).decode()


def etapa_video(client):
    arq_id = BRUTOS / "entrada.id"
    t0 = time.time()
    if arq_id.exists():
        id_ = arq_id.read_text().strip()
        print(f"[3] retomando geração já pedida: {id_}", flush=True)
    else:
        primeiro = {"type": "image", "data": jpeg_b64(VAZIO_169), "mime_type": "image/jpeg"}
        ultimo = {"type": "image", "data": jpeg_b64(FINAL_169), "mime_type": "image/jpeg"}
        pedido = client.interactions.create(
            model=MODELO_VIDEO,
            input=[primeiro, ultimo, {"type": "text", "text": PROMPT_VIDEO}],
            response_format={"type": "video", "aspect_ratio": "16:9", "resolution": "720p", "duration": "8s"},
            background=True,
            timeout=120,
        )
        id_ = pedido.id
        arq_id.write_text(id_)
        print(f"[3] pedido enviado ({MODELO_VIDEO}), id {id_}", flush=True)

    while True:
        it = client.interactions.get(id_, timeout=120)
        m, s = divmod(int(time.time() - t0), 60)
        print(f"[3] {m:02d}:{s:02d}  status: {it.status}", flush=True)
        if it.status == "completed":
            break
        if it.status in ("failed", "cancelled", "incomplete", "budget_exceeded"):
            arq_id.unlink(missing_ok=True)
            erros = "; ".join(f"{e.code}: {e.message}" for e in (it.errors or [])) or "sem detalhes"
            raise SystemExit(f"A geração terminou com status {it.status!r}: {erros}")
        time.sleep(10)

    dados = it.output_video.data
    VIDEO.write_bytes(base64.b64decode(dados) if isinstance(dados, str) else dados)
    arq_id.unlink(missing_ok=True)
    print(f"    -> {VIDEO.relative_to(RAIZ)}")


def etapa_final():
    """Troca os últimos quadros pelo quadro final exato (sem salto visível) e segura 0,5 s nele."""
    print("[4] fixando o último quadro no quadro final exato...", flush=True)
    filtro = (
        "[0:v]scale=1280:720,setsar=1,fps=24,format=yuv420p,trim=end_frame=191,setpts=PTS-STARTPTS[v];"
        "[1:v]scale=1280:720,setsar=1,fps=24,format=yuv420p,trim=duration=0.75,setpts=PTS-STARTPTS[f];"
        "[v][f]xfade=transition=fade:duration=0.25:offset=7.71[out]"
    )
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(VIDEO), "-loop", "1", "-i", str(FINAL_169),
        "-filter_complex", filtro, "-map", "[out]", "-an", "-c:v", "libx264", "-crf", "16", "-preset", "slow",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(VIDEO_FINAL),
    ], check=True)
    print(f"    -> {VIDEO_FINAL.relative_to(RAIZ)}")


def main():
    chave = os.getenv("GEMINI_API_KEY")
    if not chave:
        raise SystemExit("Defina GEMINI_API_KEY no .env")
    client = genai.Client(api_key=chave, http_options={"api_version": "v1beta"})
    if not FINAL_169.exists():
        etapa_final_169(client)
    if not VAZIO_169.exists():
        etapa_vazio(client)
    if os.getenv("SO_IMAGENS") == "1":
        return
    if not VIDEO.exists():
        etapa_video(client)
    etapa_final()


if __name__ == "__main__":
    main()
