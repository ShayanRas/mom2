# src/leadsubmitter/notifier.py
import json
import smtplib
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from email.message import EmailMessage


class Notifier(ABC):
    @abstractmethod
    def alert(self, message: str): ...
    @abstractmethod
    def summary(self, stats: dict): ...


class ConsoleNotifier(Notifier):
    def __init__(self):
        self.sent = []
    def alert(self, message: str):
        self.sent.append(message); print(f"[ALERT] {message}", flush=True)
    def summary(self, stats: dict):
        line = "[SUMMARY] " + ", ".join(f"{k}={v}" for k, v in stats.items())
        self.sent.append(line); print(line, flush=True)


def _http_post(url: str, data: dict):
    body = urllib.parse.urlencode(data).encode()
    urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=15)


class TelegramNotifier(Notifier):
    def __init__(self, token: str, chat_id: str, _post=_http_post):
        self.token, self.chat_id, self._post = token, chat_id, _post
    def _send(self, text: str):
        self._post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                   {"chat_id": self.chat_id, "text": text})
    def alert(self, message: str):
        self._send(message)
    def summary(self, stats: dict):
        self._send("Daily summary: " + ", ".join(f"{k}={v}" for k, v in stats.items()))


class EmailNotifier(Notifier):
    def __init__(self, host, port, user, password, to_addr):
        self.host, self.port, self.user, self.password, self.to_addr = (
            host, port, user, password, to_addr)
    def _send(self, subject: str, text: str):
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.user, self.to_addr, subject
        msg.set_content(text)
        with smtplib.SMTP(self.host, self.port) as s:
            s.starttls(); s.login(self.user, self.password); s.send_message(msg)
    def alert(self, message: str):
        self._send("[leadsubmitter] ALERT", message)
    def summary(self, stats: dict):
        self._send("[leadsubmitter] daily summary",
                   ", ".join(f"{k}={v}" for k, v in stats.items()))


def make_notifier(cfg) -> Notifier:
    if cfg.kind == "telegram":
        return TelegramNotifier(cfg.telegram_token, cfg.telegram_chat_id)
    if cfg.kind == "email":
        return EmailNotifier(cfg.smtp_host, cfg.smtp_port, cfg.smtp_user,
                             cfg.smtp_password, cfg.email_to)
    return ConsoleNotifier()
