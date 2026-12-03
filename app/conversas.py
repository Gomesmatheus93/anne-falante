"""Registro das conversas com a Ane (o que foi falado e o que ela respondeu).

Onde fica guardado:
- DATABASE_URL definida (ex.: Postgres grátis do Render): no banco, que sobrevive a reinícios.
  O disco do Render grátis é apagado a cada deploy/reinício, por isso o banco.
- Sempre também em logs/conversas.jsonl (no computador local é o que vale).
- E uma linha "conversa:" no log (no Render aparece em Logs, guardado por alguns dias).

Ver: /relatorio na página (pede a mesma senha da página).
Gravar nunca pode atrapalhar a apresentação: qualquer erro aqui só vira aviso no log.
"""

import asyncio
import datetime as dt
import html
import json
import logging
import os
import secrets
from zoneinfo import ZoneInfo

from .config import RAIZ

log = logging.getLogger("ane")

ARQUIVO = RAIZ / "logs" / "conversas.jsonl"
FUSO = ZoneInfo("America/Sao_Paulo")
URL_BANCO = os.getenv("DATABASE_URL", "").strip()

_tabela_pronta = False


def nova_sessao() -> str:
    return dt.datetime.now(FUSO).strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)


def _conectar():
    import psycopg   # só carrega se houver banco
    return psycopg.connect(URL_BANCO, connect_timeout=8, autocommit=True)


def _preparar(con):
    global _tabela_pronta
    if _tabela_pronta:
        return
    con.execute("""CREATE TABLE IF NOT EXISTS conversas (
        id BIGSERIAL PRIMARY KEY,
        quando TIMESTAMPTZ NOT NULL DEFAULT now(),
        sessao TEXT NOT NULL,
        quem TEXT NOT NULL,
        texto TEXT NOT NULL,
        obs TEXT NOT NULL DEFAULT '')""")
    _tabela_pronta = True


def _gravar(item: dict):
    try:
        ARQUIVO.parent.mkdir(exist_ok=True)
        with open(ARQUIVO, "a", encoding="utf-8") as f:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    except OSError as e:
        log.warning("não foi possível gravar a conversa no arquivo: %r", e)
    if URL_BANCO:
        try:
            with _conectar() as con:
                _preparar(con)
                con.execute("INSERT INTO conversas (quando, sessao, quem, texto, obs) VALUES (%s, %s, %s, %s, %s)",
                            (item["quando"], item["sessao"], item["quem"], item["texto"], item["obs"]))
        except Exception as e:
            log.warning("não foi possível gravar a conversa no banco: %r", e)


async def registrar(sessao: str, quem: str, texto: str, obs: str = ""):
    """quem: 'pessoa' (o que o Flávio/plateia falou) ou 'ane'."""
    texto = (texto or "").strip()
    if not texto:
        return
    item = {"quando": dt.datetime.now(FUSO).isoformat(timespec="milliseconds"),
            "sessao": sessao, "quem": quem, "texto": texto, "obs": obs}
    log.info("conversa: %s", json.dumps(item, ensure_ascii=False))
    await asyncio.to_thread(_gravar, item)


def _ler() -> tuple[list[dict], str]:
    if URL_BANCO:
        try:
            with _conectar() as con:
                _preparar(con)
                linhas = con.execute(
                    "SELECT quando, sessao, quem, texto, obs FROM conversas ORDER BY quando, id").fetchall()
            return ([{"quando": q.astimezone(FUSO).isoformat(timespec="milliseconds"), "sessao": s, "quem": w,
                      "texto": t, "obs": o} for q, s, w, t, o in linhas], "banco de dados")
        except Exception as e:
            log.warning("não foi possível ler as conversas do banco: %r", e)
    itens = []
    if ARQUIVO.exists():
        for linha in ARQUIVO.read_text(encoding="utf-8").splitlines():
            try:
                itens.append(json.loads(linha))
            except json.JSONDecodeError:
                pass
    return itens, "arquivo local" + (" (o banco falhou)" if URL_BANCO else "")


def _agrupar(itens: list[dict]) -> list[dict]:
    sessoes: dict[str, dict] = {}
    for it in itens:
        s = sessoes.setdefault(it["sessao"], {"sessao": it["sessao"], "inicio": it["quando"], "falas": []})
        s["falas"].append(it)
    return sorted(sessoes.values(), key=lambda s: s["inicio"])


def _data_br(iso: str) -> str:
    return f"{iso[8:10]}/{iso[5:7]}/{iso[0:4]}"


async def relatorio_md() -> str:
    itens, fonte = await asyncio.to_thread(_ler)
    sessoes = _agrupar(itens)
    pessoas = sum(1 for i in itens if i["quem"] == "pessoa")
    out = ["# Conversas com a Ane", "",
           f"Fonte: {fonte}. Sessões: {len(sessoes)}. Falas: {pessoas}. Respostas da Ane: {len(itens) - pessoas}.", ""]
    dia = None
    for s in sessoes:
        if s["inicio"][:10] != dia:
            dia = s["inicio"][:10]
            out += [f"## {_data_br(dia)}", ""]
        out += [f"### Sessão das {s['inicio'][11:16]}", ""]
        for f in s["falas"]:
            nome = "Ane" if f["quem"] == "ane" else "Pessoa"
            extra = f" _({f['obs']})_" if f["obs"] else ""
            out.append(f"- `{f['quando'][11:16]}` **{nome}:** {f['texto']}{extra}")
        out.append("")
    return "\n".join(out)


async def relatorio_html() -> str:
    itens, fonte = await asyncio.to_thread(_ler)
    sessoes = _agrupar(itens)
    pessoas = sum(1 for i in itens if i["quem"] == "pessoa")
    partes = []
    dia = None
    for s in reversed(sessoes):   # mais recentes primeiro
        if s["inicio"][:10] != dia:
            dia = s["inicio"][:10]
            partes.append(f"<h2>{_data_br(dia)}</h2>")
        falas = "".join(
            f'<div class="fala {html.escape(f["quem"])}"><span class="hora">{f["quando"][11:16]}</span>'
            f'<b>{"Ane" if f["quem"] == "ane" else "Pessoa"}:</b> {html.escape(f["texto"])}'
            + (f' <i>({html.escape(f["obs"])})</i>' if f["obs"] else "") + "</div>"
            for f in s["falas"])
        partes.append(f'<section><h3>Sessão das {s["inicio"][11:16]}</h3>{falas}</section>')
    corpo = "".join(partes) or "<p>Nenhuma conversa registrada ainda.</p>"
    return f"""<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Conversas com a Ane</title>
<style>body{{margin:0 auto;max-width:900px;padding:24px;background:#0b1024;color:#e8ecff;font:16px/1.5 system-ui,sans-serif}}
h1{{margin:0 0 4px}}.info{{color:#9aa3d6;margin:0 0 20px}}a{{color:#9fb0ff}}
section{{background:#141a3a;border-radius:12px;padding:12px 16px;margin:12px 0}}h3{{margin:0 0 8px;font-size:15px;color:#9aa3d6}}
.fala{{padding:4px 0}}.fala.ane b{{color:#7fe3b0}}.fala.pessoa b{{color:#9fb0ff}}.hora{{color:#6b74a8;margin-right:8px;font-size:13px}}
i{{color:#ff8fa6}}</style></head><body><h1>Conversas com a Ane</h1>
<p class="info">Fonte: {html.escape(fonte)} · {len(sessoes)} sessões · {pessoas} falas ·
{len(itens) - pessoas} respostas · <a href="/relatorio?formato=md">baixar em Markdown</a></p>
{corpo}</body></html>"""
