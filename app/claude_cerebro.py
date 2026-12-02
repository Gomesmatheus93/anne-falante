"""Cérebro da Ane com Claude (Anthropic): QUEM DECIDE O QUE A ANE DIZ é o Claude.

Dois jeitos de ligar (o servidor escolhe):
- Anam completo (padrão com Anam): o Anam ouve, transcreve, fala e mexe a boca; a página manda
  o texto da sua fala para o servidor e o Claude devolve a resposta em pedaços (falar()).
- Gemini como ouvido e voz: o Gemini chama a ferramenta "responder_ane", o Claude escreve
  a resposta (responder()) e o Gemini só lê em voz alta.

O roteiro é o mesmo: persona.md (+ conhecimento.md) vira a instrução de sistema do Claude.
A chave ANTHROPIC_API_KEY fica só no .env e no backend, nunca no navegador nem no git.
"""

import logging
import time
from collections.abc import AsyncIterator

import anthropic
from google.genai import types

from .persona import REGRA_IDIOMA, instrucao_sistema

log = logging.getLogger("ane")

FERRAMENTA = "responder_ane"
MAX_HISTORIA = 40   # mensagens guardadas (20 trocas) — o roteiro inteiro cabe com folga

# Instrução do Gemini neste modo: ele não pensa, só ouve e lê o texto do Claude.
INSTRUCAO_VOZ = REGRA_IDIOMA + f"""
# PAPEL
Você é somente a VOZ da Ane, assistente virtual da Alle Energia. Você não decide o que dizer.
- Toda vez que alguém falar com você, chame IMEDIATAMENTE a ferramenta {FERRAMENTA}, passando em
  "fala" exatamente o que a pessoa disse, em português do Brasil. Não diga nada antes de chamar.
- Quando a ferramenta devolver "texto", fale esse texto em voz alta, palavra por palavra, com
  entonação calorosa e natural de brasileira. Não acrescente, não resuma, não comente, não traduza.
- Se "texto" vier vazio, não diga nada.
"""

REGRAS_CLAUDE = """
## Como você está sendo usada (sistema)
- Você é a mente da Ane. Sua resposta será lida em voz alta por uma voz sintética, ao vivo, no palco.
- A fala do usuário chega por transcrição automática de áudio: pode ter palavras erradas ou cortadas.
  Interprete sempre como português do Brasil e pelo contexto do roteiro.
- Escreva só o que a Ane fala: texto corrido, sem markdown, listas, emojis, aspas de cena,
  indicações de palco ou descrições de ação. Números por extenso.
- Seja breve como numa conversa falada, a não ser que o roteiro peça uma fala mais longa.
- Nunca invente números, nomes ou fatos que não estejam no roteiro ou no conhecimento.
- Se a fala for só ruído, eco ou algo sem sentido, responda com uma frase curta pedindo para repetir.
"""


def ferramenta_gemini() -> types.Tool:
    return types.Tool(function_declarations=[types.FunctionDeclaration(
        name=FERRAMENTA,
        description="Obtém o que a Ane deve responder à fala do usuário. Chame para TODA fala do usuário.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"fala": types.Schema(type="STRING", description="O que o usuário disse, em português do Brasil.")},
            required=["fala"],
        ),
    )])


class CerebroClaude:
    def __init__(self, chave: str, modelo: str, esforco: str):
        self.cliente = anthropic.AsyncAnthropic(api_key=chave, max_retries=1, timeout=20.0)
        self.modelo = modelo
        self.esforco = esforco
        self.historia: list[dict] = []
        self.sistema = ""
        self.reiniciar()

    def reiniciar(self):
        """Conversa nova (tecla R): relê persona.md e esquece a conversa."""
        self.historia = []
        self.sistema = instrucao_sistema() + "\n" + REGRAS_CLAUDE

    async def falar(self, fala: str) -> AsyncIterator[str]:
        """Resposta em pedaços, à medida que o Claude escreve (o avatar já começa a falar)."""
        fala = (fala or "").strip()
        if not fala:
            return
        self.historia.append({"role": "user", "content": fala})
        partes: list[str] = []
        t0 = time.monotonic()
        primeiro = None
        completa = False
        motivo = None
        try:
            async with self.cliente.beta.messages.stream(
                model=self.modelo,
                max_tokens=2048,
                system=[{"type": "text", "text": self.sistema, "cache_control": {"type": "ephemeral"}}],
                messages=self.historia[-MAX_HISTORIA:],
                output_config={"effort": self.esforco},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            ) as fluxo:
                async for texto in fluxo.text_stream:
                    if primeiro is None:
                        primeiro = time.monotonic() - t0
                    partes.append(texto)
                    yield texto
                final = await fluxo.get_final_message()
                motivo = final.stop_reason
            completa = True
            if not partes:
                log.warning("Claude não respondeu (motivo=%s)", motivo)
                partes.append("Meu chefe, a plateia riu e eu perdi o fim. Repete?")
                yield partes[0]
        finally:
            dito = "".join(partes).strip()
            if dito:
                # interrompida: a história guarda só o que chegou a ser dito
                self.historia.append({"role": "assistant",
                                      "content": dito if completa else dito + " (interrompida)"})
            else:
                self.historia.pop()
            log.info("Claude: 1º pedaço em %s ms, total %.0f ms%s | %r",
                     round(primeiro * 1000) if primeiro is not None else "-",
                     (time.monotonic() - t0) * 1000, "" if completa else " (interrompida)", dito)

    async def responder(self, fala: str) -> str:
        fala = (fala or "").strip()
        if not fala:
            return ""
        self.historia.append({"role": "user", "content": fala})
        t0 = time.monotonic()
        try:
            resp = await self.cliente.beta.messages.create(
                model=self.modelo,
                max_tokens=2048,
                system=[{"type": "text", "text": self.sistema, "cache_control": {"type": "ephemeral"}}],
                messages=self.historia[-MAX_HISTORIA:],
                output_config={"effort": self.esforco},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except Exception:
            self.historia.pop()          # não deixa uma fala sem resposta na história
            raise
        texto = " ".join(b.text for b in resp.content if b.type == "text").strip()
        if resp.stop_reason == "refusal" or not texto:
            log.warning("Claude não respondeu (motivo=%s)", resp.stop_reason)
            self.historia.pop()
            return "Desculpe, pode repetir?"
        self.historia.append({"role": "assistant", "content": texto})
        log.info("Claude (%s): %.0f ms | cache lido=%s | %r", resp.model, (time.monotonic() - t0) * 1000,
                 resp.usage.cache_read_input_tokens, texto)
        return texto


def mensagem_amigavel_claude(erro: Exception) -> str:
    if isinstance(erro, anthropic.AuthenticationError):
        return "A chave da Anthropic foi recusada. Confira ANTHROPIC_API_KEY no arquivo .env."
    if isinstance(erro, anthropic.PermissionDeniedError):
        return "A chave da Anthropic não tem permissão para este modelo. Confira CLAUDE_MODELO no .env."
    if isinstance(erro, anthropic.NotFoundError):
        return "Modelo do Claude não encontrado. Confira CLAUDE_MODELO no arquivo .env."
    if isinstance(erro, anthropic.RateLimitError):
        return "Limite de uso da Anthropic atingido. Verifique os créditos no console da Anthropic."
    if isinstance(erro, (anthropic.APIConnectionError, anthropic.APITimeoutError)):
        return "Sem conexão com o Claude. Verifique a internet."
    return f"Falha ao consultar o Claude ({type(erro).__name__})."
