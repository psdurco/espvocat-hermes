"""Hermes agent client: one voice turn = one headless Hermes session turn."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time

log = logging.getLogger("bridge.agent")

VOICE_STYLE = (
    " [Voz: sua resposta será falada por um alto-falante pequeno, como numa "
    "ligação telefônica. Fale em português do Brasil, com tom leve e acolhedor: "
    "frases curtas, no máximo 2 ou 3 frases (até 22 palavras cada), sem markdown, "
    "listas, emojis, símbolos, URLs ou caminhos; escreva números, moedas, datas e "
    "horas por extenso; use só vírgula, ponto, exclamação e interrogação; varie o "
    "início, use expressões naturais como olha, então ou né com moderação, e nunca "
    "soletre. Se o pedido for só um cumprimento ou agradecimento, responda em uma "
    "única frase curta. Não se despeça nem diga até a próxima ou tchau a menos que "
    "o usuário tenha se despedido. Não diga que vai verificar, nem peraí, se não "
    "for usar ferramenta nenhuma. Não repita a pergunta do usuário. Se o usuário "
    "interrompeu a resposta anterior, continue de onde parou sem recomeçar.]"
)


class HermesAgent:
    def __init__(
        self,
        session: str = "hermes_espvocat",
        binary: str = "hermes",
        model: str | None = None,
        timeout: float = 180.0,
        cwd: str | None = None,
    ) -> None:
        self.session = session
        self.binary = binary
        self.model = model
        self.timeout = timeout
        self.cwd = cwd or os.getcwd()
        self.turns = 0

    def ask(self, text: str) -> tuple[str, float]:
        """Return (answer_text, elapsed_seconds)."""
        try:
            from . import i18n
            lang_instr = i18n.voice_instruction()
        except Exception:  # noqa: BLE001
            lang_instr = ""
        prompt = text.strip() + VOICE_STYLE + lang_instr
        cmd = [
            self.binary, "chat",
            "-q", prompt,
            "--oneshot", "-Q",
            "--continue", self.session,
            "--create-if-missing",
            "--format", "stream-json",
        ]
        if self.model:
            cmd += ["-m", self.model]
        t0 = time.time()
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=self.timeout, cwd=self.cwd
            )
        except subprocess.TimeoutExpired:
            log.error("hermes turn timed out after %.0fs", self.timeout)
            try:
                from . import i18n
                msg = i18n.agent_timeout()
            except Exception:  # noqa: BLE001
                msg = "Desculpe, isso demorou demais e eu parei."
            return msg, time.time() - t0

        answer = ""
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "result":
                answer = (event.get("text") or "").strip()
        if not answer:
            log.warning("no result event; stderr tail: %s", (proc.stderr or "")[-400:])
        self.turns += 1
        return answer, time.time() - t0

    async def ask_async(self, text: str) -> tuple[str, float]:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self.ask, text)
