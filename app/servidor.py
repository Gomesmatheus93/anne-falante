"""Servidor local: entrega a página e faz a ponte WebSocket com a Gemini Live API.

Rodar:  python -m app.servidor
"""

import asyncio
import hashlib
import hmac
import html
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import conversas
from .config import RAIZ, carregar
from .gemini_sessao import Ponte
from .ponte_claude import PonteClaude

(RAIZ / "logs").mkdir(exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler(RAIZ / "logs" / "ane.log", encoding="utf-8")],
)
logging.getLogger("google_genai").setLevel(logging.WARNING)
log = logging.getLogger("ane")

CFG = carregar()
SEM_CACHE = {"Cache-Control": "no-store"}

PASTA_ASSETS = RAIZ / "assets"
PASTA_ASSETS.mkdir(exist_ok=True)

app = FastAPI(title="Ane ao vivo")


@app.middleware("http")
async def sem_cache_velho(request, call_next):
    # O navegador sempre confere se o arquivo mudou (responde 304 se não mudou):
    # trocou um vídeo, a foto ou o CSS => basta recarregar a página.
    resposta = await call_next(request)
    if request.url.path.startswith(("/static/", "/assets/")):
        resposta.headers["Cache-Control"] = "no-cache"
    return resposta


# ---------- senha da página (SENHA_PAGINA) ----------
# Na nuvem o link é público: sem senha, qualquer um gastaria os minutos do Anam e os créditos
# da Anthropic. A senha vira um cookie; a página e o WebSocket só funcionam com ele.
COOKIE_ACESSO = "ane_acesso"


def _ficha() -> str:
    return hashlib.sha256(("ane-ao-vivo:" + CFG.senha).encode()).hexdigest()


def _liberado(cookies) -> bool:
    return not CFG.senha or hmac.compare_digest(cookies.get(COOKIE_ACESSO, ""), _ficha())


@app.middleware("http")
async def exigir_senha(request: Request, call_next):
    if CFG.senha and request.url.path != "/entrar" and not _liberado(request.cookies):
        if request.url.path == "/":
            return RedirectResponse("/entrar", status_code=303)
        return JSONResponse({"erro": "senha necessária"}, status_code=401)
    return await call_next(request)


def _pagina_senha(erro: str = "") -> HTMLResponse:
    aviso = f'<p class="erro">{html.escape(erro)}</p>' if erro else ""
    return HTMLResponse(f"""<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Ane ao vivo</title>
<style>body{{margin:0;height:100vh;display:grid;place-items:center;background:#0b1024;color:#e8ecff;
font-family:system-ui,sans-serif}}form{{display:grid;gap:12px;width:280px}}
input,button{{font-size:18px;padding:12px;border-radius:10px;border:1px solid #3a4580;background:#141a3a;color:inherit}}
button{{background:#5b6cff;border:0;cursor:pointer}}.erro{{color:#ff8fa6;margin:0}}</style></head>
<body><form method="post" action="/entrar"><h2 style="margin:0">Ane ao vivo</h2>{aviso}
<input type="password" name="senha" placeholder="Senha" autofocus autocomplete="current-password">
<button type="submit">Entrar</button></form></body></html>""", headers=SEM_CACHE)


@app.get("/entrar")
async def entrar_pagina():
    return _pagina_senha()


@app.post("/entrar")
async def entrar(request: Request):
    dados = urllib.parse.parse_qs((await request.body()).decode(errors="replace"))
    senha = (dados.get("senha") or [""])[0]
    if not CFG.senha or not hmac.compare_digest(senha.encode(), CFG.senha.encode()):
        await asyncio.sleep(1)   # atrasa quem tenta adivinhar
        return _pagina_senha("Senha incorreta.")
    resp = RedirectResponse("/", status_code=303)
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    resp.set_cookie(COOKIE_ACESSO, _ficha(), max_age=30 * 24 * 3600, httponly=True,
                    secure=https, samesite="lax")
    return resp


app.mount("/static", StaticFiles(directory=RAIZ / "static"), name="static")
app.mount("/assets", StaticFiles(directory=PASTA_ASSETS), name="assets")


@app.get("/")
async def pagina():
    return FileResponse(RAIZ / "static" / "index.html", headers=SEM_CACHE)


def provedor_ao_vivo() -> str | None:
    """Qual avatar ao vivo (boca sincronizada) usar. Sem nenhum: vídeos locais de assets/."""
    return CFG.provedor_ao_vivo()


ANAM_URL = "https://api.anam.ai"


@app.get("/api/anam/sessao")
async def anam_sessao():
    """Token de sessão do Anam (modo 'passthrough': a voz do Gemini move a boca da avatar).
    A chave fica aqui; a página recebe só o token temporário."""
    if provedor_ao_vivo() != "anam":
        return JSONResponse({"ativo": False, "motivo": "Anam não está em uso"}, headers=SEM_CACHE)
    if CFG.conversa_anam():
        # Anam completo: o Anam ouve (transcrição em português) e fala com voz própria;
        # quem escreve as respostas é o Claude, pela página (llmId CUSTOMER_CLIENT_V1).
        persona = {
            "avatarId": CFG.anam_avatar,
            "avatarModel": CFG.anam_modelo,
            "voiceId": CFG.anam_voz,
            "llmId": "CUSTOMER_CLIENT_V1",
            "languageCode": "pt",
            "skipGreeting": True,
            "voiceDetectionOptions": {
                "endOfSpeechSensitivity": CFG.anam_fim_fala,
                "silenceBeforeSkipTurnSeconds": 0,       # não fala sozinha quando a sala fica quieta
                "silenceBeforeSessionEndSeconds": 300,   # 5 min sem ninguém falar: encerra (economiza minutos)
            },
        }
    else:
        # passthrough: a voz do Gemini move a boca da avatar
        persona = {
            "avatarId": CFG.anam_avatar,
            "avatarModel": CFG.anam_modelo,
            "enableAudioPassthrough": True,
        }
    corpo = {
        "personaConfig": persona,
        "maxSessions": 3,            # o SDK tenta até 3 vezes se a conexão falhar
        "sessionOptions": {"videoQuality": "high"},
    }
    req = urllib.request.Request(
        ANAM_URL + "/v1/auth/session-token", method="POST", data=json.dumps(corpo).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {CFG.anam_chave}",
                 "User-Agent": "ane-ao-vivo/1.0"},
    )

    def pedir():
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Anam respondeu {e.code}: {e.read().decode(errors='replace')[:300]}") from e

    try:
        dados = await asyncio.to_thread(pedir)
    except Exception as e:
        log.warning("Anam: não foi possível criar a sessão: %s", e)
        return JSONResponse({"ativo": False, "motivo": str(e)}, headers=SEM_CACHE)
    log.info("Anam: sessão criada (avatar %s, modelo %s)", CFG.anam_avatar, CFG.anam_modelo)
    return JSONResponse({"ativo": True, "session_token": dados["sessionToken"],
                         "conversa": CFG.conversa_anam(), "sessao_max_s": CFG.anam_sessao_max},
                        headers=SEM_CACHE)


SIMLI_URL = "https://api.simli.ai"


def _simli(metodo: str, caminho: str, corpo: dict | None = None):
    req = urllib.request.Request(
        SIMLI_URL + caminho, method=metodo,
        data=json.dumps(corpo).encode() if corpo is not None else None,
        headers={"Content-Type": "application/json", "x-simli-api-key": CFG.simli_chave},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        detalhe = e.read().decode(errors="replace")[:300]
        raise RuntimeError(f"Simli respondeu {e.code}: {detalhe}") from e


@app.get("/api/simli/sessao")
async def simli_sessao():
    """Cria uma sessão do avatar ao vivo. A chave fica aqui; a página recebe só um token de 5 min."""
    if provedor_ao_vivo() != "simli":
        return JSONResponse({"ativo": False, "motivo": "não definida: Simli não está em uso"}, headers=SEM_CACHE)
    pedido = {
        "faceId": CFG.simli_rosto,
        "handleSilence": True,
        "maxSessionLength": 3600,
        "maxIdleTime": 600,
        "streaming_width": 768,
        "streaming_height": 768,
    }
    try:
        token, ice = await asyncio.gather(
            asyncio.to_thread(_simli, "POST", "/compose/token", pedido),
            asyncio.to_thread(_simli, "GET", "/compose/ice"),
        )
    except Exception as e:
        log.warning("Simli: não foi possível criar a sessão: %s", e)
        return JSONResponse({"ativo": False, "motivo": str(e)}, headers=SEM_CACHE)
    if token.get("warnings"):
        log.info("Simli avisos: %s", token["warnings"])
    log.info("Simli: sessão criada (rosto %s)", CFG.simli_rosto)
    return JSONResponse({"ativo": True, "session_token": token["session_token"], "ice_servers": ice},
                        headers=SEM_CACHE)


@app.get("/api/avatar")
async def avatar():
    """Diz à página qual foto/vídeos existem em assets/ (lido a cada carregamento: basta trocar o arquivo)."""
    cfg = {}
    arq = PASTA_ASSETS / "avatar.json"
    if arq.exists():
        try:
            cfg = json.loads(arq.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            log.warning("assets/avatar.json inválido: %s", e)

    def existe(nome):
        return bool(nome) and (PASTA_ASSETS / nome).is_file()

    foto = cfg.get("foto")
    if not existe(foto):
        foto = next((p.name for p in sorted(PASTA_ASSETS.iterdir())
                     if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")), None)
    videos = {}
    for estado in ("ociosa", "ouvindo", "pensando", "falando"):
        nome = (cfg.get("videos") or {}).get(estado)
        candidatos = [nome] + [f"{estado}{ext}" for ext in (".mp4", ".webm")]
        achado = next((c for c in candidatos if existe(c)), None)
        if achado:
            videos[estado] = f"/assets/{achado}"
    # rastreamento da boca por vídeo (gerado por rastrear_boca.py): ociosa.webm -> ociosa.boca.json
    rastros = {}
    for url in set(videos.values()):
        nome = url.rsplit("/", 1)[-1].rsplit(".", 1)[0] + ".boca.json"
        if existe(nome):
            rastros[url] = f"/assets/{nome}"
    return JSONResponse({
        "foto": f"/assets/{foto}" if foto else None,
        "boca": cfg.get("boca"),
        "centro_aneis": cfg.get("video_centro_aneis") if videos else cfg.get("centro_aneis"),
        "videos": videos,
        "rastros": rastros,
        "falando_modo": cfg.get("falando_modo"),
        "video_falando_inicio": cfg.get("video_falando_inicio"),
        "boca_atraso_ms": cfg.get("boca_atraso_ms", 0),
        "ao_vivo": provedor_ao_vivo(),
        "entrada_digital": CFG.entrada_digital,
    }, headers=SEM_CACHE)


@app.get("/relatorio")
async def relatorio(formato: str = "html"):
    """Tudo o que foi falado com a Ane (protegido pela senha da página)."""
    if formato == "md":
        return Response(await conversas.relatorio_md(), media_type="text/markdown; charset=utf-8",
                        headers={**SEM_CACHE, "Content-Disposition": 'attachment; filename="conversas_com_a_ane.md"'})
    return HTMLResponse(await conversas.relatorio_html(), headers=SEM_CACHE)


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    if not _liberado(websocket.cookies):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    log.info("navegador conectado")
    if CFG.conversa_anam():
        await PonteClaude(websocket, CFG).rodar()
    else:
        await Ponte(websocket, CFG).rodar()


def main():
    avatar = {"anam": "Anam",
              "liveavatar": "HeyGen LiveAvatar" + (" (sandbox)" if CFG.liveavatar_sandbox else ""),
              "simli": "Simli"}.get(provedor_ao_vivo(), "vídeos locais")
    if CFG.conversa_anam():
        modo = f"Anam ouve e fala, Claude pensa ({CFG.claude_modelo})"
    elif CFG.usar_claude():
        modo = f"Gemini ouve e fala ({CFG.modelo}, voz {CFG.voz}), Claude pensa ({CFG.claude_modelo}), avatar: {avatar}"
    else:
        modo = f"Gemini ({CFG.modelo}, voz {CFG.voz}), avatar: {avatar}"
    print(f"\n  Ane ao vivo em http://localhost:{CFG.porta}  — {modo}\n")
    if CFG.host != "127.0.0.1" and not CFG.senha:
        raise SystemExit("Servidor aberto na internet SEM senha: defina SENHA_PAGINA (no Render: Environment).")
    uvicorn.run(app, host=CFG.host, port=CFG.porta, log_level="warning",
                proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
