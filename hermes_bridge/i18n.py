"""Pacotes de idioma da ponte ESPVOCAT.

PT-BR é o idioma nativo (padrão). Idiomas suportados: pt-BR, en-US, es-ES,
zh-CN. O idioma fica persistido em data/settings.json e pode ser trocado pelo
aparelho (menu Configurações > Idioma) ou por comando de voz ("fale em inglês").

Tudo que é falado/escrito pela ponte (wake acks, fillers, conversa social,
despedida, erros, prompt do Whisper, código do Whisper/XTTS, instrução de
idioma do agente, regexes e filtros de ruído) sai daqui.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = ROOT / "data" / "settings.json"
DEFAULT_LANGUAGE = "pt-BR"

SUPPORTED = ("pt-BR", "en-US", "es-ES", "zh-CN")

_ALIASES = {
    "pt": "pt-BR", "pt-br": "pt-BR", "ptbr": "pt-BR", "portuguese": "pt-BR",
    "portugues": "pt-BR", "português": "pt-BR", "portunhol": "pt-BR",
    "en": "en-US", "en-us": "en-US", "enus": "en-US", "english": "en-US",
    "ingles": "en-US", "inglês": "en-US",
    "es": "es-ES", "es-es": "es-ES", "eses": "es-ES", "spanish": "es-ES",
    "espanol": "es-ES", "español": "es-ES", "espanhol": "es-ES",
    "zh": "zh-CN", "zh-cn": "zh-CN", "zhcn": "zh-CN", "chinese": "zh-CN",
    "chines": "zh-CN", "chinês": "zh-CN", "chino": "es-ES", "mandarim": "zh-CN",
    "mandarin": "zh-CN", "中文": "zh-CN", "汉语": "zh-CN", "普通话": "zh-CN",
}

_lock = threading.RLock()
_current = None          # cache do idioma atual
_compiled: dict[str, dict] = {}

# ---------------------------------------------------------------------------
# pacotes
# ---------------------------------------------------------------------------
_PACKS: dict[str, dict] = {}

_PACKS["pt-BR"] = {
    "name": "Português (Brasil)",
    "name_pt": "português do Brasil",
    "whisper_lang": "pt",
    "xtts_lang": "pt",
    "kokoro_lang": "pt-br",
    "num2words_lang": "pt_BR",
    "whisper_prompt": (
        "Hermes. Previsão do tempo, temperatura, ligar, desligar, "
        "playlist, volume, arquivos, pasta Downloads."
    ),
    "wake_acks": ("Oi! Pode falar.", "Oi, tudo bem? Pode falar.", "Pois não?"),
    "fillers": {
        "question": ("Boa pergunta, deixa eu ver.", "Hum, deixa eu conferir aqui.",
                     "Deixa eu ver rapidinho.", "Olha, só um instante."),
        "command": ("Deixa eu ver rapidinho.", "Hum, peraí que eu já te falo.",
                    "Já te respondo, viu?", "Calma, deixa eu checar aqui."),
        "other": ("Deixa eu ver rapidinho.", "Olha, só um instante.", "Já te respondo, viu?"),
    },
    "social": {
        "thanks": ("Por nada!", "De nada, imagina.", "Disponha!", "Eu que agradeço."),
        "greeting": ("Oi! Tudo bem?", "Oi, tudo ótimo por aqui. E com você?",
                     "Olá! Em que posso ajudar?"),
        "howru": ("Tudo ótimo! E você?", "Tudo tranquilo por aqui. E com você?"),
        "ack": ("Beleza!", "Certo!", "Combinado!"),
        "sorry": ("Imagina, sem problema.", "Tudo bem, não foi nada."),
        "compliment": ("Que bom que gostou!", "Valeu, você também é ótimo!", "Obrigado!"),
    },
    "social_patterns": (
        ("thanks", r"^(?:muito\s+|mil\s+|super\s+)?(?:obrigad[oa]|obrigadinho|valeu|vlw|"
                   r"brigad[oa]|agradeç[oa]|agradecido|thanks|thank you)"
                   r"(?:[\s,]+(?:mesmo|viu|t[áa]|hermes|herm[eê]s|pela ajuda))*[\s!.,?]*$"),
        ("greeting", r"^(?:(?:oi+|ol[áa]|hey|salve|e\s+a[ií]|fala\s+a[ií]|eae)"
                     r"(?:\s+(?:hermes|herm[eê]s|tudo bem|tudo certo))?|bom dia|boa tarde|"
                     r"boa noite|al[oô])[\s!.,?]*$"),
        ("ack", r"^(?:ok|okay|okey|t[áa]|beleza|certo|entendi|legal|show|perfeito|"
                r"combinado|boa|aham|uhum|sim)[\s!.,]*$"),
        ("howru", r"^(?:(?:oi|ol[áa]|hermes|herm[eê]s)\s+)?(?:tudo\s+bem|tudo\s+certo|"
                  r"como\s+(?:voc[êe]|vai|est[áa]|est[áa]\s+indo|t[áa])|beleza|tranquilo|"
                  r"tranquila|de\s+boa)(?:\s+(?:com\s+voc[êe]|hoje|hermes|herm[eê]s))*"
                  r"[\s!.,?]*$"),
        ("sorry", r"^(?:desculp[ae]|foi\s+mal|perd[ãa]o|me\s+desculp[ae])[\s!.,]*$"),
        ("compliment", r"^(?:voc[êe]\s+[ée]\s+(?:legal|demais|incr[íi]vel|[óo]tim[oa]|bom|"
                       r"boa)|gosto\s+(?:muito\s+)?de\s+voc[êe]|adorei|que\s+legal|"
                       r"muito\s+bom|parab[ée]ns)[\s!.,]*$"),
    ),
    "goodbye_re": (
        r"^[\s,.;!?]*(?:(?:ok|okay|t[áa]|beleza|valeu|obrigad[oa]|muito obrigad[oa]|oi|"
        r"ol[áa]|hermes|herm[eê]s)[\s,]+)*"
        r"(?:tchau|xau|adeus|at[eé] logo|at[eé] mais|at[eé] a pr[óo]xima|encerrar|encerra|"
        r"finalizar|pode desligar|desliga|desligar|pode dormir|dormir|pode parar|"
        r"para de ouvir|parar de ouvir|fim da conversa)"
        r"[\s,.;!?]*(?:(?:tchau|xau|hermes|herm[eê]s|viu|t[áa]|ent[ãa]o)\s*)*[\s,.;!?]*$"
    ),
    "goodbye_reply": "Tchau! Até a próxima!",
    "backchannel": "uhum hum aham sim ta tá certo ok okay okey beleza entendi legal claro",
    "question_re": (
        r"\b(quanto|quantos|quantas|qual|quais|quando|onde|por\s*qu[eê]|porque|como|quem|"
        r"o\s+que|ser[áa]|tem\s+como|d[áa]\s+para|me\s+diz|me\s+diga|voc[êe]\s+sabe)\b"
    ),
    "command_re": (
        r"\b(abra|abre|abrir|liga|ligar|desliga|desligar|toc[ae]|tocar|coloc[ae]|coloca|"
        r"aumenta|aumente|abaixa|abaixe|diminui|pesquis[ae]|pesquisar|procura|procurar|"
        r"reinicie|reiniciar|reinicia|mostra|mostre|manda|mande|envia|envie|faz|fa[çc]a|"
        r"chama|chame|verifica|verifique|ajusta|ajuste|define|defina|me\s+conta|me\s+fala)\b"
    ),
    "wake_prefix_words": (
        "oi o ô ó ow opa olá ola alô alo hey ei aí ai escuta escute fala fale por favor tá ta "
        "tudo bem bom dia boa tarde boa noite hermes hermês érmes"
    ),
    "wake_re": r"\b(?:hermes|herm[eêéè]s|hermez|h[eé]rmes|erme?s|erm[eê]s|herme)\b",
    "junk_words": "legenda legendas inscreva inscrição curta compartilhe canal vídeo videos "
                  "assistir música musica marcia gqx",
    "stopwords": "a o as os e de da do das dos em no na nos nas um uma uns umas que com "
                 "pra para seu sua meu minha é ei ah oh tá tô né",
    "language_changed": "Agora estou falando em português.",
    "no_answer": "Não consegui responder agora.",
    "agent_timeout": "Desculpe, isso demorou demais e eu parei.",
    "language_instruction": "O idioma de interação escolhido agora é português do Brasil; "
                            "responda somente nesse idioma.",
}

_PACKS["en-US"] = {
    "name": "English (US)",
    "name_pt": "inglês",
    "whisper_lang": "en",
    "xtts_lang": "en",
    "kokoro_lang": "en-us",
    "num2words_lang": "en",
    "whisper_prompt": (
        "Hermes. Weather, temperature, turn on, turn off, playlist, volume, "
        "files, Downloads folder."
    ),
    "wake_acks": ("Yes?", "Hi! Go ahead.", "I'm listening."),
    "fillers": {
        "question": ("Good question, let me check.", "Hmm, let me look that up.",
                     "One moment, let me see.", "Just a second."),
        "command": ("Let me check quickly.", "Hmm, one moment please.",
                    "I'll get that for you.", "Hold on, let me check."),
        "other": ("Let me check quickly.", "Just a second.", "I'll get that for you."),
    },
    "social": {
        "thanks": ("You're welcome!", "No problem at all.", "Anytime!", "Glad to help."),
        "greeting": ("Hi! How are you?", "Hello! How can I help?", "Hi there!"),
        "howru": ("I'm great, thanks! And you?", "All good here. How about you?"),
        "ack": ("Alright!", "Got it!", "Okay!"),
        "sorry": ("No worries.", "That's alright."),
        "compliment": ("Thank you!", "Glad you liked it!", "You're too kind!"),
    },
    "social_patterns": (
        ("thanks", r"^(?:thanks|thank you|thank you very much|thanks a lot|many thanks|"
                   r"cheers|thx|appreciate it|thank u)"
                   r"(?:[\s,]+(?:hermes|a lot|so much|buddy|again))*[\s!.,?]*$"),
        ("greeting", r"^(?:(?:hi+|hey|hello|yo)(?:\s+(?:hermes|there))?|good morning|"
                     r"good afternoon|good evening)[\s!.,?]*$"),
        ("ack", r"^(?:ok|okay|sure|alright|got it|fine|cool|great|nice|yes|yeah|yep)"
                r"[\s!.,]*$"),
        ("howru", r"^(?:hi\s+|hey\s+)?(?:how are you|how's it going|how is it going|"
                  r"what's up|whats up|how you doing)[\s!.,?]*$"),
        ("sorry", r"^(?:sorry|my bad|excuse me|apologies)[\s!.,]*$"),
        ("compliment", r"^(?:you are (?:great|awesome|amazing|cool)|i love you|good job|"
                       r"well done|nice work|awesome)[\s!.,]*$"),
    ),
    "goodbye_re": (
        r"^[\s,.;!?]*(?:(?:ok|okay|alright|thanks|thank you|hi|hey|hermes)[\s,]+)*"
        r"(?:bye|goodbye|good bye|bye bye|see you|see you later|good night|shut down|"
        r"stop listening|turn off|end conversation|that's all|thats all)"
        r"[\s,.;!?]*(?:(?:hermes|now|thanks|please)\s*)*[\s,.;!?]*$"
    ),
    "goodbye_reply": "Bye! See you next time!",
    "backchannel": "yeah yes ok okay uh huh uhum hm hmm right sure cool yep alright got it",
    "question_re": (
        r"\b(what|which|when|where|who|why|how|can you|could you|do you know|is it|"
        r"are there|would you)\b"
    ),
    "command_re": (
        r"\b(open|play|turn on|turn off|switch|set|increase|decrease|raise|lower|search|"
        r"find|show|send|check|start|stop|call|tell me)\b"
    ),
    "wake_prefix_words": "hi hey hello yo ok okay hermes",
    "wake_re": r"\b(?:hermes|herm[eêéè]s|hermez|h[eé]rmes|erme?s|erm[eê]s)\b",
    "junk_words": "subtitles subtitle channel subscribe watching transcription amara "
                  "like and subscribe",
    "stopwords": "the a an and or of to in on is it this that my your please by org community",
    "language_changed": "Okay, I'm speaking English now.",
    "no_answer": "Sorry, I couldn't answer that right now.",
    "agent_timeout": "Sorry, that took too long and I stopped.",
    "language_instruction": "The chosen interaction language is now English; always reply "
                            "in English.",
}

_PACKS["es-ES"] = {
    "name": "Español (ES)",
    "name_pt": "espanhol",
    "whisper_lang": "es",
    "xtts_lang": "es",
    "kokoro_lang": "es",
    "num2words_lang": "es",
    "whisper_prompt": (
        "Hermes. Clima, temperatura, encender, apagar, lista de reproducción, "
        "volumen, archivos, carpeta Descargas."
    ),
    "wake_acks": ("¿Sí?", "¡Hola! Dime.", "Te escucho."),
    "fillers": {
        "question": ("Buena pregunta, déjame ver.", "Mmm, déjame revisar.",
                     "Un momento, voy a ver."),
        "command": ("Déjame ver rapidito.", "Mmm, espera un momento.",
                    "Ya te digo.", "Un segundo."),
        "other": ("Déjame ver rapidito.", "Un segundo.", "Ya te digo."),
    },
    "social": {
        "thanks": ("¡De nada!", "No hay de qué.", "Con gusto.", "¡Un placer!"),
        "greeting": ("¡Hola! ¿Qué tal?", "¡Hola! ¿En qué puedo ayudarte?"),
        "howru": ("¡Todo bien! ¿Y tú?", "Todo tranquilo por aquí. ¿Y tú?"),
        "ack": ("¡Vale!", "Entendido.", "Perfecto."),
        "sorry": ("No pasa nada.", "Tranquilo, no fue nada."),
        "compliment": ("¡Gracias!", "¡Qué bueno que te guste!", "¡Gracias a ti!"),
    },
    "social_patterns": (
        ("thanks", r"^(?:gracias|muchas gracias|mil gracias|te lo agradezco)"
                   r"(?:[\s,]+(?:hermes|por todo|de nuevo))*[\s!.,?]*$"),
        ("greeting", r"^(?:(?:hola+|buenas|hey)(?:\s+hermes)?|buenos d[íi]as|buenas tardes|"
                     r"buenas noches)[\s!.,?]*$"),
        ("ack", r"^(?:ok|okay|vale|de acuerdo|entendido|perfecto|genial|bien|s[íi]|claro)"
                r"[\s!.,]*$"),
        ("howru", r"^(?:hola\s+)?(?:qué tal|qué pasa|todo bien|c[óo]mo est[áa]s|c[óo]mo vas)"
                  r"[\s!.,?]*$"),
        ("sorry", r"^(?:perd[óo]n|perdona|lo siento|disculpa)[\s!.,]*$"),
        ("compliment", r"^(?:eres (?:genial|incre[íi]ble|bueno)|me encanta|muy bien|"
                       r"bien hecho)[\s!.,]*$"),
    ),
    "goodbye_re": (
        r"^[\s,.;!?¡¿]*(?:(?:ok|okay|vale|gracias|hola|hermes)[\s,]+)*"
        r"(?:adi[óo]s|chau|chao|hasta luego|hasta pronto|hasta mañana|hasta la pr[óo]xima|"
        r"nos vemos|apagar|puedes apagar|cerrar|finalizar|deja de escuchar|terminar)"
        r"[\s,.;!?¡¿]*(?:(?:hermes|ya|gracias)\s*)*[\s,.;!?¡¿]*$"
    ),
    "goodbye_reply": "¡Adiós! Hasta la próxima!",
    "backchannel": "sí si vale ok okay claro bien entendido bueno ya mmm hm",
    "question_re": (
        r"\b(qu[ée]|c[óo]mo|cu[áa]ndo|d[óo]nde|qui[ée]n|por qu[ée]|porque|cu[áa]nto|"
        r"cu[áa]ntos|puedes|podr[íi]as)\b"
    ),
    "command_re": (
        r"\b(abre|abrir|pon|poner|reproduce|toca|enciende|apaga|sube|baja|aumenta|"
        r"disminuye|busca|encuentra|muestra|manda|env[íi]a|dime|cu[ée]ntame|ajusta|cambia)\b"
    ),
    "wake_prefix_words": "hola hey oi oye hermes buenas",
    "wake_re": r"\b(?:hermes|herm[eêéè]s|hermez|h[eé]rmes|erme?s|erm[eê]s)\b",
    "junk_words": "subtítulos subtitulos suscríbete suscribete canal compartir transcripción "
                  "transcripcion amara",
    "stopwords": "el la los las de del que en un una por para con es está esta y o a",
    "language_changed": "De acuerdo, ahora hablo español.",
    "no_answer": "Lo siento, no pude responder ahora.",
    "agent_timeout": "Lo siento, eso tardó demasiado y lo detuve.",
    "language_instruction": "El idioma de interacción elegido ahora es español; responde "
                            "siempre en español.",
}

_PACKS["zh-CN"] = {
    "name": "Chinese (spoken)",
    "name_pt": "chinês (mandarim)",
    "whisper_lang": "zh",
    "xtts_lang": "zh-cn",
    "kokoro_lang": "zh",
    "num2words_lang": "zh",
    "whisper_prompt": "Hermes。天气，温度，打开，关闭，播放列表，音量，文件，下载文件夹。",
    "wake_acks": ("嗯，请说。", "你好，我在听。", "请讲。"),
    "fillers": {
        "question": ("好问题，我看一下。", "嗯，我查一下。", "稍等，我看一下。"),
        "command": ("我看看。", "等一下。", "马上。"),
        "other": ("我看看。", "稍等。"),
    },
    "social": {
        "thanks": ("不客气！", "没事儿！", "不用谢！"),
        "greeting": ("你好！怎么样？", "你好！有什么可以帮你？"),
        "howru": ("我很好，你呢？", "挺好的，你呢？"),
        "ack": ("好的！", "行！", "明白了。"),
        "sorry": ("没关系。", "不要紧。"),
        "compliment": ("谢谢！", "你喜欢就好！"),
    },
    "social_patterns": (
        ("thanks", r"^(?:谢谢|多谢|感谢|谢了)(?:你|您)?[\s!.,。！？]*$"),
        ("greeting", r"^(?:你好|您好|嗨|哈喽|早上好|下午好|晚上好)(?:hermes)?"
                     r"[\s!.,。！？]*$"),
        ("ack", r"^(?:好|好的|好吧|嗯|行|可以|明白|知道了|收到)[\s!.,。！？]*$"),
        ("howru", r"^(?:你好[，,\s]*)?(?:怎么样|好吗|你好吗|最近怎么样)[\s!.,。！？?]*$"),
        ("sorry", r"^(?:对不起|抱歉|不好意思)[\s!.,。！？]*$"),
        ("compliment", r"^(?:你真棒|你真厉害|干得好|太好了)[\s!.,。！？]*$"),
    ),
    "goodbye_re": (
        r"^[\s,.;!?，。！]*(?:(?:好的|嗯|谢谢)[\s,]*)?"
        r"(?:再见|拜拜|拜了|关掉|关闭|停止聆听|退出|结束对话)"
        r"[\s,。！？!?]*$"
    ),
    "goodbye_reply": "再见！下次见！",
    "backchannel": "嗯 好 的 是 对 哦 行 啊 了",
    "question_re": r"(什么|怎么|为什么|哪|谁|几|多少|吗|能不能|可以|有没有|是不是)",
    "command_re": r"(打开|关闭|关掉|播放|设|调|搜索|搜|找|显示|发|开始|停止|告诉|调节|增加|减少|调高|调低)",
    "wake_prefix_words": "你好 嗨 嘿 喂 嗯 hermes",
    "wake_re": r"(?:hermes|herm[eêéè]s|hermez|赫尔墨斯|赫耳墨斯|荷米斯)",
    "junk_words": "字幕 订阅 转发 打赏 观看 频道 amara",
    "stopwords": "的 了 嗯 啊 呢 吗 我 你 是",
    "language_changed": "好的，我现在说中文。",
    "no_answer": "抱歉，我现在没法回答。",
    "agent_timeout": "抱歉，这个花了太久，我停下了。",
    "language_instruction": "O idioma de interação escolhido agora é chinês (mandarim); "
                            "responda somente em chinês simplificado.",
}

# pedidos de troca de idioma (aceitos em qualquer idioma)
_LANG_REQUEST_PATTERNS = {
    "pt-BR": (
        r"(?:fale|fala|falar|mude|muda|mudar|troque|troca|trocar|passe|passar|quero|prefiro|"
        r"usa|usar)\s+(?:em\s+|para\s+|pro\s+|pra\s+|o\s+)?(?:portugu[eê]s|pt)\b",
        r"(?:idioma|language)\s*(?:em|para|to|:)?\s*(?:portugu[eê]s|portuguese|pt)\b",
        r"\b(?:speak|talk|switch(?:\s+to)?|change(?:\s+(?:the\s+)?language)?(?:\s+to)?|"
        r"set(?:\s+language)?(?:\s+to)?)\s+(?:portuguese|pt)\b",
        r"\b(?:habla|hable|hablar|cambia|cambiar)\s+(?:en\s+|a\s+)?(?:portugu[eé]s|portugues)\b",
        r"(?:说|切到|切换到|用)\s*(?:葡萄牙语|葡语)",
    ),
    "en-US": (
        r"(?:fale|fala|falar|mude|muda|mudar|troque|troca|trocar|passe|passar|quero|prefiro|"
        r"usa|usar)\s+(?:em\s+|para\s+|pro\s+|pra\s+|o\s+)?(?:ingl[eê]s|english|en)\b",
        r"(?:idioma|language)\s*(?:em|para|to|:)?\s*(?:ingl[eê]s|english|en)\b",
        r"\b(?:speak|talk|switch(?:\s+to)?|change(?:\s+(?:the\s+)?language)?(?:\s+to)?|"
        r"set(?:\s+language)?(?:\s+to)?)\s+(?:english|en)\b",
        r"\b(?:habla|hable|hablar|cambia|cambiar)\s+(?:en\s+|a\s+)?(?:ingl[eé]s|ingles)\b",
        r"(?:说|切到|切换到|用)\s*(?:英语|英文)",
    ),
    "es-ES": (
        r"(?:fale|fala|falar|mude|muda|mudar|troque|troca|trocar|passe|passar|quero|prefiro|"
        r"usa|usar)\s+(?:em\s+|para\s+|pro\s+|pra\s+|o\s+)?(?:espanhol|espanol|spanish|es)\b",
        r"(?:idioma|language)\s*(?:em|para|to|:)?\s*(?:espanhol|spanish|espanol|es)\b",
        r"\b(?:speak|talk|switch(?:\s+to)?|change(?:\s+(?:the\s+)?language)?(?:\s+to)?|"
        r"set(?:\s+language)?(?:\s+to)?)\s+(?:spanish|es)\b",
        r"\b(?:habla|hable|hablar|cambia|cambiar)\s+(?:en\s+|a\s+)?(?:espa[ñn]ol|espanol)\b",
        r"(?:说|切到|切换到|用)\s*(?:西班牙语|西语)",
    ),
    "zh-CN": (
        r"(?:fale|fala|falar|mude|muda|mudar|troque|troca|trocar|passe|passar|quero|prefiro|"
        r"usa|usar)\s+(?:em\s+|para\s+|pro\s+|pra\s+|o\s+)?(?:chin[eê]s|mandarim|chinese|zh)\b",
        r"(?:idioma|language)\s*(?:em|para|to|:)?\s*(?:chin[eê]s|mandarim|chinese|zh)\b",
        r"\b(?:speak|talk|switch(?:\s+to)?|change(?:\s+(?:the\s+)?language)?(?:\s+to)?|"
        r"set(?:\s+language)?(?:\s+to)?)\s+(?:chinese|mandarin|zh)\b",
        r"\b(?:habla|hable|hablar|cambia|cambiar)\s+(?:en\s+|a\s+)?(?:chino|mandar[ií]n)\b",
        r"(?:说|切到|切换到|用)\s*(?:中文|汉语|普通话|国语)",
    ),
}


def normalize(code: str | None) -> str | None:
    if not code:
        return None
    c = code.strip().lower()
    if c in _ALIASES:
        return _ALIASES[c]
    for canonical in SUPPORTED:
        if c == canonical.lower():
            return canonical
    return None


def _compile(lang: str) -> dict:
    cached = _compiled.get(lang)
    if cached is not None:
        return cached
    raw = _PACKS[lang]
    pack = dict(raw)
    pack["social_patterns"] = tuple(
        (cat, re.compile(rx, re.IGNORECASE)) for cat, rx in raw["social_patterns"]
    )
    pack["goodbye_re"] = re.compile(raw["goodbye_re"], re.IGNORECASE)
    pack["question_re"] = re.compile(raw["question_re"], re.IGNORECASE)
    pack["command_re"] = re.compile(raw["command_re"], re.IGNORECASE)
    pack["wake_re"] = re.compile(raw["wake_re"], re.IGNORECASE)
    pack["backchannel_words"] = frozenset(raw["backchannel"].split())
    pack["wake_prefix_words"] = frozenset(raw["wake_prefix_words"].split())
    pack["junk_words"] = frozenset(
        list(re.findall(r"[a-zà-ú0-9]+", raw["junk_words"].lower()))
        + list(re.findall(r"[\u4e00-\u9fff]", raw["junk_words"]))
        + list(re.findall(r"[a-zà-ú]+", raw["stopwords"].lower()))
        + list(re.findall(r"[\u4e00-\u9fff]", raw["stopwords"]))
        + list(re.findall(r"[a-zà-ú0-9]+|[\u4e00-\u9fff]", raw["whisper_prompt"].lower()))
    )
    _compiled[lang] = pack
    return pack


def _read_settings() -> dict:
    try:
        return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _write_settings(data: dict) -> None:
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(SETTINGS_PATH)
    except OSError:
        pass


def get_language() -> str:
    global _current
    with _lock:
        if _current is None:
            code = normalize(_read_settings().get("language")) or DEFAULT_LANGUAGE
            _current = code
        return _current


def set_language(code: str | None, persist: bool = True) -> str | None:
    global _current
    canonical = normalize(code)
    if not canonical:
        return None
    with _lock:
        _current = canonical
        if persist:
            data = _read_settings()
            data["language"] = canonical
            _write_settings(data)
    return canonical


def pack() -> dict:
    return _compile(get_language())


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
_TOKEN_RE = re.compile(r"[a-zà-ú0-9]+|[\u4e00-\u9fff]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def whisper_lang() -> str:
    return pack()["whisper_lang"]


def whisper_prompt() -> str:
    return pack()["whisper_prompt"]


def xtts_lang() -> str:
    return pack()["xtts_lang"]


def kokoro_lang() -> str:
    return pack()["kokoro_lang"]


def num2words_lang() -> str:
    return pack()["num2words_lang"]


def language_name() -> str:
    return pack()["name"]


def language_name_pt() -> str:
    return pack()["name_pt"]


def voice_instruction() -> str:
    return " " + pack()["language_instruction"]


def wake_acks() -> tuple[str, ...]:
    return pack()["wake_acks"]


def fillers(intent: str) -> tuple[str, ...]:
    f = pack()["fillers"]
    return f.get(intent) or f.get("other") or tuple()


def fillers_all() -> list[str]:
    out: list[str] = []
    for phrases in pack()["fillers"].values():
        out.extend(phrases)
    return out


def social_replies(category: str) -> tuple[str, ...]:
    return pack()["social"].get(category, ())


def social_all_phrases() -> list[str]:
    out: list[str] = []
    for phrases in pack()["social"].values():
        out.extend(phrases)
    return out


def prewarm_phrases() -> list[str]:
    return list(dict.fromkeys(
        list(fillers_all()) + list(wake_acks()) + social_all_phrases()
        + [pack()["language_changed"], pack()["goodbye_reply"], pack()["no_answer"]]
    ))


def social_reply(text: str) -> str | None:
    import random

    t = (text or "").strip()
    if not t or len(t) > 48:
        return None
    toks = _tokens(t)
    if not toks or len(toks) > 6:
        return None
    for category, pattern in pack()["social_patterns"]:
        if pattern.match(t):
            phrases = pack()["social"].get(category)
            if phrases:
                return random.choice(phrases)
    return None


def is_backchannel(text: str) -> bool:
    toks = _tokens(text)
    p = pack()
    if not (1 <= len(toks) <= 3):
        return False
    if p["whisper_lang"] == "zh":
        joined = "".join(toks)
        words = p["backchannel_words"]
        return all(ch in words for ch in joined) or joined in words
    return all(t in p["backchannel_words"] for t in toks)


def is_goodbye(text: str) -> bool:
    return bool(pack()["goodbye_re"].search(text or ""))


def goodbye_reply() -> str:
    return pack()["goodbye_reply"]


def language_changed_reply() -> str:
    return pack()["language_changed"]


def no_answer() -> str:
    return pack()["no_answer"]


def agent_timeout() -> str:
    return pack()["agent_timeout"]


def classify_intent(text: str) -> str:
    p = pack()
    if p["question_re"].search(text or ""):
        return "question"
    if p["command_re"].search(text or ""):
        return "command"
    return "other"


def pick_filler(intent: str, last: str) -> str:
    import random

    phrases = fillers(intent) or tuple(pack()["fillers"].get("other") or ())
    phrase = random.choice(phrases)
    if phrase == last and len(phrases) > 1:
        phrase = random.choice([x for x in phrases if x != phrase])
    return phrase


def is_noise_text(text: str) -> bool:
    """Ruído: vazio/curto demais ou só palavras do prompt/stopwords/alucinações
    do Whisper no idioma atual (ex.: whisper repetindo o --prompt)."""
    p = pack()
    toks = _tokens(text)
    if not toks:
        return True
    if len(toks) == 1 and len(toks[0]) <= 2:
        return True
    junk = p["junk_words"]
    if all(t in junk for t in toks):
        return True
    return False


def split_wake_phrase(text: str) -> tuple[bool, str]:
    """Separa a wake word ('Oi Hermes', 'Hermes', ...) do comando."""
    text = text or ""
    p = pack()
    m = p["wake_re"].search(text)
    if not m:
        return False, text
    before_tokens = _tokens(text[:m.start()])
    rest = text[m.end():]
    if before_tokens and not all(w in p["wake_prefix_words"] for w in before_tokens):
        rest = text[:m.start()] + " " + rest
    rest = re.sub(r"^[\s,.;:!?，。！？\-–—]+", "", rest)
    rest = re.sub(r"\s+", " ", rest).strip()
    return True, rest


def detect_language_request(text: str) -> str | None:
    """Comando de voz para trocar o idioma (em qualquer idioma). Devolve o
    código canônico (pt-BR/en-US/es-ES/zh-CN) ou None."""
    t = (text or "").strip().lower()
    if not t:
        return None
    for code, patterns in _LANG_REQUEST_PATTERNS.items():
        for rx in patterns:
            if re.search(rx, t, re.IGNORECASE):
                return code
    return None
