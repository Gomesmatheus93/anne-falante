"""Configuração lida do arquivo .env (nunca exposta ao navegador, exceto os campos de ajuste de áudio)."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")


def _num(nome, padrao, tipo=float):
    valor = os.getenv(nome, "").strip()
    try:
        return tipo(valor) if valor else padrao
    except ValueError:
        return padrao


@dataclass(frozen=True)
class Config:
    chave: str
    modelo: str
    voz: str
    porta: int
    host: str                # 127.0.0.1 no computador; 0.0.0.0 na nuvem (Render define PORT)
    senha: str               # SENHA_PAGINA: se definida, a página pede senha (obrigatório na nuvem)
    # Detecção de fala (VAD) no servidor do Gemini
    vad_inicio: str          # "alta" ou "baixa": sensibilidade para perceber que você começou a falar
    vad_fim: str             # "alta" ou "baixa": sensibilidade para perceber que você parou
    vad_silencio_ms: int     # silêncio necessário para ela considerar que você terminou
    vad_prefixo_ms: int      # fala mínima antes de confirmar início (evita disparos por ruído)
    # Portão anti-eco no navegador (caixa de som)
    eco_portao: float        # nível mínimo (0 a 1) para o microfone passar enquanto ela fala; 0 desliga
    eco_segurar_ms: int      # depois de aberto, o portão fica aberto por este tempo
    # Avatar ao vivo com boca sincronizada (Simli). Sem chave => usa os vídeos locais.
    simli_chave: str
    simli_rosto: str         # face_id do avatar (padrão: "Anna", avatar de exemplo da Simli)
    simli_ativo: bool
    # Avatar ao vivo HeyGen LiveAvatar (modo LITE). Se houver chave, tem prioridade sobre a Simli.
    liveavatar_chave: str
    liveavatar_avatar: str   # avatar_id (padrão: "Wayne", único permitido no modo sandbox)
    liveavatar_sandbox: bool # sandbox: grátis, sessões de ~1 min, só o Wayne
    # Avatar ao vivo Anam (avatar próprio a partir de foto, inclusive no plano grátis)
    anam_chave: str
    anam_avatar: str
    anam_modelo: str         # cara-4.1-express (rápido) | cara-4 | cara-4-latest
    # Qual avatar ao vivo usar: anam | liveavatar | simli | nenhum. Vazio = o primeiro com chave.
    avatar_ao_vivo: str
    entrada_digital: bool    # entrada da Ane com efeito de materialização na primeira deixa
    # Cérebro: "claude" = o Claude decide o que a Ane diz e o Gemini só ouve e fala;
    # "gemini" = o Gemini faz tudo sozinho (mais rápido). Vazio = claude se houver chave.
    cerebro: str
    anthropic_chave: str
    claude_modelo: str
    claude_esforco: str      # low | medium | high (mais alto = respostas mais pensadas, mais lentas)
    # Anam completo: o Anam ouve e fala (voz própria); o Claude só pensa. Sem Gemini na conversa.
    anam_conversa: bool
    anam_voz: str            # voiceId do Anam (voz feminina brasileira)
    anam_fim_fala: float     # 0 a 1: quão rápido o Anam decide que você terminou de falar
    anam_sessao_max: float   # segundos que uma sessão do Anam dura no plano (grátis 180)

    def conversa_anam(self) -> bool:
        return self.anam_conversa and self.usar_claude() and self.provedor_ao_vivo() == "anam"

    def usar_claude(self) -> bool:
        if self.cerebro == "gemini":
            return False
        return bool(self.anthropic_chave)

    def provedor_ao_vivo(self) -> str | None:
        disponiveis = {
            "anam": bool(self.anam_chave and self.anam_avatar),
            "liveavatar": bool(self.liveavatar_chave),
            "simli": bool(self.simli_ativo and self.simli_chave),
        }
        if self.avatar_ao_vivo in ("nenhum", "local", "0"):
            return None
        if self.avatar_ao_vivo in disponiveis:
            return self.avatar_ao_vivo if disponiveis[self.avatar_ao_vivo] else None
        return next((nome for nome, ok in disponiveis.items() if ok), None)


def carregar() -> Config:
    return Config(
        chave=os.getenv("GEMINI_API_KEY", "").strip(),
        modelo=os.getenv("GEMINI_MODEL", "gemini-3.8-live").strip(),
        voz=os.getenv("GEMINI_VOZ", "Kore").strip(),
        porta=_num("PORT", 0, int) or _num("PORTA", 8000, int),
        host=os.getenv("HOST", "").strip() or ("0.0.0.0" if os.getenv("PORT") else "127.0.0.1"),
        senha=os.getenv("SENHA_PAGINA", "").strip(),
        vad_inicio=os.getenv("VAD_SENSIBILIDADE_INICIO", "alta").strip().lower(),
        vad_fim=os.getenv("VAD_SENSIBILIDADE_FIM", "alta").strip().lower(),
        vad_silencio_ms=_num("VAD_SILENCIO_MS", 350, int),
        vad_prefixo_ms=_num("VAD_PREFIXO_MS", 200, int),
        eco_portao=_num("ECO_PORTAO", 0.04),
        eco_segurar_ms=_num("ECO_SEGURAR_MS", 600, int),
        simli_chave=os.getenv("SIMLI_API_KEY", "").strip(),
        simli_rosto=os.getenv("SIMLI_FACE_ID", "").strip() or "14c60d62-6ebf-424d-b626-1f4f91c33b04",
        simli_ativo=os.getenv("SIMLI_ATIVO", "1").strip().lower() not in ("0", "nao", "não", "false", "off"),
        liveavatar_chave=os.getenv("LIVEAVATAR_API_KEY", "").strip(),
        liveavatar_avatar=os.getenv("LIVEAVATAR_AVATAR_ID", "").strip() or "dd73ea75-1218-4ef3-92ce-606d5f7fbc0a",
        liveavatar_sandbox=os.getenv("LIVEAVATAR_SANDBOX", "1").strip().lower() not in ("0", "nao", "não", "false", "off"),
        anam_chave=os.getenv("ANAM_API_KEY", "").strip(),
        anam_avatar=os.getenv("ANAM_AVATAR_ID", "").strip(),
        anam_modelo=os.getenv("ANAM_MODELO", "").strip() or "cara-4.1-express",
        avatar_ao_vivo=os.getenv("AVATAR_AO_VIVO", "").strip().lower(),
        entrada_digital=os.getenv("ENTRADA_DIGITAL", "1").strip().lower() not in ("0", "nao", "não", "false", "off"),
        cerebro=os.getenv("CEREBRO", "").strip().lower(),
        anthropic_chave=os.getenv("ANTHROPIC_API_KEY", "").strip(),
        claude_modelo=os.getenv("CLAUDE_MODELO", "").strip() or "claude-opus-5-5",
        claude_esforco=os.getenv("CLAUDE_ESFORCO", "").strip().lower() or "low",
        anam_conversa=os.getenv("ANAM_CONVERSA", "1").strip().lower() not in ("0", "nao", "não", "false", "off"),
        anam_voz=os.getenv("ANAM_VOZ", "").strip() or "76b011eb-f2bd-5800-a226-c26a3336cbe7",   # Raquel (BR)
        anam_fim_fala=_num("ANAM_FIM_FALA", 0.6),
        anam_sessao_max=_num("ANAM_SESSAO_MAX", 180),
    )
