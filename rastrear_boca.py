"""
Rastreia a posição da boca em cada quadro de um vídeo da Ane (cabeça se mexe um pouco),
para a página abrir o queixo no lugar certo, sincronizado com o volume da voz.

Uso:
    python rastrear_boca.py              # rastreia assets/brutos/ociosa.mp4
    python rastrear_boca.py ociosa ouvindo

Saída: assets/<estado>.boca.json  ->  {"fps", "largura", "altura", "pontos": [[x, y], ...]}
A boca do 1º quadro vem de assets/avatar.json ("boca", nas coordenadas da foto), convertida
para o recorte 9:16 do vídeo (o mesmo usado em gerar_videos.py).
"""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parent
ASSETS = RAIZ / "assets"
CORTE_X = (261, 1020)   # mesmo recorte de gerar_videos.py (foto 1080x1350 -> 9:16)
BUSCA = 40              # deslocamento máximo procurado entre quadros (px)


def ler_quadros(caminho: Path):
    info = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,r_frame_rate",
         "-of", "csv=p=0", str(caminho)], capture_output=True, text=True, check=True).stdout.strip().split(",")
    w, h = int(info[0]), int(info[1])
    num, den = info[2].split("/")
    fps = float(num) / float(den)
    bruto = subprocess.run(["ffmpeg", "-v", "error", "-i", str(caminho), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                           capture_output=True, check=True).stdout
    return np.frombuffer(bruto, np.uint8).reshape(-1, h, w).astype(np.float32), w, h, fps


def boca_inicial(w, h):
    cfg = json.loads((ASSETS / "avatar.json").read_text(encoding="utf-8"))
    b = cfg["boca"]
    esc_x = w / (CORTE_X[1] - CORTE_X[0])
    esc_y = h / 1350
    return (b["x"] - CORTE_X[0]) * esc_x, b["y"] * esc_y


def casar(regiao: np.ndarray, modelo: np.ndarray):
    """Posição (dy, dx) onde o modelo melhor se encaixa na região (menor soma de diferenças²), via FFT."""
    th, tw = modelo.shape
    rh, rw = regiao.shape
    m = modelo - modelo.mean()
    # correlação cruzada
    F = np.fft.rfft2(regiao, s=(rh + th, rw + tw))
    G = np.fft.rfft2(m[::-1, ::-1], s=(rh + th, rw + tw))
    corr = np.fft.irfft2(F * G, s=(rh + th, rw + tw))[th - 1:rh, tw - 1:rw]
    # energia local da região (para normalizar)
    integ = np.pad(np.cumsum(np.cumsum(regiao ** 2, 0), 1), ((1, 0), (1, 0)))
    soma = integ[th:, tw:] - integ[:-th, tw:] - integ[th:, :-tw] + integ[:-th, :-tw]
    integ1 = np.pad(np.cumsum(np.cumsum(regiao, 0), 1), ((1, 0), (1, 0)))
    soma1 = integ1[th:, tw:] - integ1[:-th, tw:] - integ1[th:, :-tw] + integ1[:-th, :-tw]
    var = soma - soma1 ** 2 / (th * tw)
    ncc = corr / np.sqrt(np.maximum(var, 1e-6) * (m ** 2).sum())
    return np.unravel_index(np.argmax(ncc), ncc.shape), float(ncc.max())


def rastrear(estado: str):
    origem = ASSETS / "brutos" / f"{estado}.mp4"
    quadros, w, h, fps = ler_quadros(origem)
    bx, by = boca_inicial(w, h)
    # modelo: nariz + boca + queixo do 1º quadro (região bem texturizada)
    mw, mh = 170, 150
    x0, y0 = int(bx - mw / 2), int(by - 70)
    modelo = quadros[0, y0:y0 + mh, x0:x0 + mw]

    pontos, confianca = [], []
    dx_ant, dy_ant = 0, 0
    for q in quadros:
        rx0 = max(0, x0 + dx_ant - BUSCA); ry0 = max(0, y0 + dy_ant - BUSCA)
        regiao = q[ry0:ry0 + mh + 2 * BUSCA, rx0:rx0 + mw + 2 * BUSCA]
        (py, px), c = casar(regiao, modelo)
        dx_ant, dy_ant = rx0 + px - x0, ry0 + py - y0
        pontos.append([bx + dx_ant, by + dy_ant])
        confianca.append(c)

    p = np.array(pontos)
    suave = np.copy(p)                      # média móvel de 3 quadros (tira tremidas)
    suave[1:-1] = (p[:-2] + p[1:-1] + p[2:]) / 3
    saida = {
        "fps": fps, "largura": w, "altura": h,
        "escala": w / (CORTE_X[1] - CORTE_X[0]),   # foto -> vídeo, para converter tamanhos da boca
        "pontos": [[round(float(x), 1), round(float(y), 1)] for x, y in suave],
    }
    destino = ASSETS / f"{estado}.boca.json"
    destino.write_text(json.dumps(saida), encoding="utf-8")
    mov = np.ptp(p, 0)
    print(f"[{estado}] {len(p)} quadros | boca inicial ({bx:.0f}, {by:.0f}) | movimento máx "
          f"{mov[0]:.0f}x{mov[1]:.0f} px | confiança mín {min(confianca):.2f} -> {destino.relative_to(RAIZ)}")


if __name__ == "__main__":
    for e in sys.argv[1:] or ["ociosa"]:
        rastrear(e)
