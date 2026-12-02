"""Instrução de sistema da Ane: lida de persona.md (e conhecimento.md, se existir) a cada conversa nova.

Edite persona.md e aperte R na página (reiniciar conversa): a nova versão vale na hora,
sem reiniciar o servidor.
"""

import logging

from .config import RAIZ

log = logging.getLogger("ane")

# Regras técnicas de fala ao vivo (valem para qualquer persona).
REGRAS_DE_VOZ = """
## Regras de voz (sistema)
- Fale sempre e somente em português do Brasil, com pronúncia brasileira natural.
- Você está numa conversa por voz em tempo real: nada de markdown, listas, emojis ou símbolos.
- Diga números por extenso, como se fala em voz alta.
"""

# Vai no TOPO da instrução: com áudio curto/ruidoso o modelo às vezes "ouve" espanhol e responde em espanhol.
REGRA_IDIOMA = """# IDIOMA (regra mais importante)
Você fala SOMENTE português do Brasil, em TODAS as respostas, sem exceção.
Mesmo que a fala que você ouviu pareça estar em espanhol, inglês ou outro idioma, ou venha cortada
ou com ruído, trate como português do Brasil mal ouvido e responda em português do Brasil.
Nunca responda em espanhol.
"""

INSTRUCAO_RESERVA = (
    "Você é a Ane, assistente virtual da Alle Energia. Fale sempre e somente em português do Brasil. "
    "Seja calorosa e responda em no máximo duas ou três frases curtas, sem listas."
)


def instrucao_sistema() -> str:
    partes = []
    for nome in ("persona.md", "conhecimento.md"):
        arq = RAIZ / nome
        if arq.is_file():
            texto = arq.read_text(encoding="utf-8").strip()
            if texto:
                partes.append(texto)
    if not partes:
        log.warning("persona.md não encontrado: usando instrução provisória")
        return REGRA_IDIOMA + "\n" + INSTRUCAO_RESERVA
    return REGRA_IDIOMA + "\n" + "\n\n".join(partes) + "\n" + REGRAS_DE_VOZ
