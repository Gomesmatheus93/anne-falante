"""
Ponte do modo "Anam completo": o Anam (no navegador) ouve, transcreve e fala; aqui só o Claude pensa.

Navegador -> servidor (texto JSON)
    {"tipo": "fala", "id": "...", "texto": "..."}   o Flávio terminou de falar (transcrição do Anam)
    {"tipo": "cancelar"}                             ele interrompeu a Ane: para de escrever
    {"tipo": "reiniciar"}                            conversa nova (relê persona.md)
    {"tipo": "latencia" | "diag", ...}               só para o log
Servidor -> navegador
    {"tipo": "config" | "estado" | "erro", ...}
    {"tipo": "resposta", "id": "...", "texto": "pedaço"}   a Ane já pode ir falando
    {"tipo": "resposta_fim", "id": "..."}
"""

import asyncio
import json
import logging

from fastapi import WebSocket

from . import conversas
from .claude_cerebro import CerebroClaude, mensagem_amigavel_claude
from .config import Config

log = logging.getLogger("ane")

FALA_DE_ERRO = "Flávio, tive um probleminha de conexão aqui. Pode repetir?"


class PonteClaude:
    def __init__(self, ws: WebSocket, cfg: Config):
        self.ws = ws
        self.cfg = cfg
        self.cerebro = CerebroClaude(cfg.anthropic_chave, cfg.claude_modelo, cfg.claude_esforco)
        self.tarefa: asyncio.Task | None = None
        self._trava = asyncio.Lock()
        self.sessao = conversas.nova_sessao()

    async def _enviar(self, dados: dict):
        async with self._trava:
            await self.ws.send_text(json.dumps(dados, ensure_ascii=False))

    def _cancelar(self):
        if self.tarefa and not self.tarefa.done():
            self.tarefa.cancel()
        self.tarefa = None

    async def rodar(self):
        log.info("conversa: Anam ouve e fala; Claude (%s, esforço %s) pensa",
                 self.cfg.claude_modelo, self.cfg.claude_esforco)
        await self._enviar({"tipo": "config", "conversa": "anam", "eco_portao": 0,
                            "eco_segurar_ms": self.cfg.eco_segurar_ms})
        await self._enviar({"tipo": "estado", "valor": "pronta"})
        try:
            while True:
                msg = await self.ws.receive()
                if msg["type"] == "websocket.disconnect":
                    return
                if msg.get("text") is None:
                    continue                  # áudio não é usado neste modo (o Anam tem o microfone)
                try:
                    dados = json.loads(msg["text"])
                except json.JSONDecodeError:
                    continue
                tipo = dados.get("tipo")
                if tipo == "fala":
                    self._cancelar()          # fala nova substitui qualquer resposta em andamento
                    self.tarefa = asyncio.create_task(
                        self._responder(str(dados.get("id") or ""), str(dados.get("texto") or "")))
                elif tipo == "cancelar":
                    if self.tarefa and not self.tarefa.done():
                        log.info("resposta interrompida pelo Flávio")
                    self._cancelar()
                elif tipo == "reiniciar":
                    log.info("conversa reiniciada pelo usuário")
                    self._cancelar()
                    self.cerebro.reiniciar()
                elif tipo == "latencia":
                    log.info("latência total no navegador: %s ms", dados.get("ms"))
                elif tipo == "diag":
                    # o relatório periódico (a cada 5 s, tem "mic_max") só no modo detalhado: senão enche o log
                    nivel = logging.DEBUG if "mic_max" in dados else logging.INFO
                    log.log(nivel, "diagnóstico do navegador: %s", json.dumps(dados, ensure_ascii=False))
        finally:
            self._cancelar()
            log.info("navegador desconectado")

    async def _responder(self, id_: str, texto: str):
        log.info("Flávio: %r", texto)
        asyncio.create_task(conversas.registrar(self.sessao, "pessoa", texto))
        enviou = False
        partes: list[str] = []
        obs = ""
        try:
            async for pedaco in self.cerebro.falar(texto):
                enviou = True
                partes.append(pedaco)
                await self._enviar({"tipo": "resposta", "id": id_, "texto": pedaco})
        except asyncio.CancelledError:
            obs = "interrompida"
            raise
        except Exception as e:
            log.warning("erro ao consultar o Claude: %r", e)
            obs = "erro: " + type(e).__name__
            await self._enviar({"tipo": "erro", "mensagem": mensagem_amigavel_claude(e)})
            if not enviou:
                partes.append(FALA_DE_ERRO)
                await self._enviar({"tipo": "resposta", "id": id_, "texto": FALA_DE_ERRO})
        finally:
            # grava em segundo plano (não atrasa a resposta, nem quando ela é interrompida)
            asyncio.create_task(conversas.registrar(self.sessao, "ane", "".join(partes), obs))
        await self._enviar({"tipo": "resposta_fim", "id": id_})
