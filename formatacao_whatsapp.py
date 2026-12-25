import re


def limpar_formatacao_whatsapp(texto: str) -> str:
    if not isinstance(texto, str) or not texto:
        return texto

    limpo = texto.replace("\r\n", "\n")

    # Títulos Markdown (### Título -> *Título*)
    limpo = re.sub(r"(?m)^#{1,6}\s+(.+?)\s*$", r"*\1*", limpo)

    # Links Markdown ([Texto](https://...) -> Texto (https://...))
    limpo = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 (\2)", limpo)

    # Listas com hífen ou asterisco no início da linha -> bolinha limpa
    limpo = re.sub(r"(?m)^[ \t]*[-*][ \t]+", "• ", limpo)

    # Negrito Markdown (**texto** -> *texto* padrão WhatsApp)
    limpo = re.sub(r"\*\*\s*([^*\n]+?)\s*\*\*", r"*\1*", limpo)

    # Sublinhado/itálico duplo (__texto__ -> _texto_)
    limpo = re.sub(r"__\s*([^_\n]+?)\s*__", r"_\1_", limpo)

    # Crases de código inline (`texto` -> texto)
    limpo = re.sub(r"`([^`\n]+?)`", r"\1", limpo)

    # Remove excesso de quebras de linha seguidas
    limpo = re.sub(r"\n{3,}", "\n\n", limpo)

    return limpo.strip()
