#!/usr/bin/env python3
"""Bind a token from Instagram Login to the prayer account using a private TTY."""
import getpass
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ACCOUNT = "17841460892483516"
USERNAME = "lubyashieboga"
GRAPH = "https://graph.instagram.com/v23.0"
FACEBOOK_GRAPH = "https://graph.facebook.com/v23.0"
CONFIG = Path.home() / ".config/instagram-lubyashieboga/credentials.json"


class VerificationError(ValueError):
    """Only predefined diagnostics may be displayed to the operator."""


def token_from_input(raw):
    token = raw.strip()
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
        token = token[1:-1].strip()
    if token == USERNAME or token == "@" + USERNAME:
        raise VerificationError("Вставлено имя профиля. Оставьте терминал открытым и скопируйте маркер в окне Meta.")
    if token.startswith(("ssh ", "http://", "https://", "~/", "/home/")) or token == "instagram-prayers-connect":
        raise VerificationError("Вставлена команда или ссылка. Сначала запустите команду, затем скопируйте маркер в окне Meta.")
    if "…" in token or "..." in token or "••" in token or "***" in token:
        raise VerificationError("Вставлен сокращённый или скрытый текст. Скопируйте полное значение в окне выдачи маркера.")
    if token.isdecimal():
        raise VerificationError("Введено число. Скопируйте сам маркер из окна «Сгенерировать маркер» для @lubyashieboga.")
    if not token or not token.isascii() or any(not c.isprintable() or c.isspace() for c in token):
        raise VerificationError("Вставьте маркер целиком одной строкой.")
    return token


def lookup(path, token, stage, *, graph=GRAPH):
    request = urllib.request.Request(
        graph + path, headers={"Authorization": "Bearer " + token}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        # A provider message may echo request parameters. Only show numeric codes.
        message = ""
        try:
            details = json.load(error).get("error", {})
            code = details.get("code")
            subcode = details.get("error_subcode")
            message = str(details.get("message", "")).lower()
        except (ValueError, AttributeError):
            code = subcode = None
        codes = [f"HTTP {error.code}"]
        if type(code) is int:
            codes.append(f"код Meta {code}")
        if type(subcode) is int:
            codes.append(f"подкод {subcode}")
        hint = ""
        if code == 190 and "cannot parse" in message:
            hint = " Meta не смогла распознать строку маркера. Скопируйте её целиком кнопкой в окне выдачи маркера."
        elif code == 190 and (subcode == 463 or "expired" in message):
            hint = " Срок действия маркера истёк. Сгенерируйте новый в строке lubyashieboga."
        elif code == 190:
            hint = " Сгенерируйте новый маркер в строке lubyashieboga."
        elif code in (10, 200):
            hint = " Проверьте разрешения приложения для этого профиля."
        raise VerificationError(f"{stage} — Meta отклонила запрос ({', '.join(codes)}).{hint}") from None


def verify(token):
    # Facebook Login uses an EAA token and the professional account node.
    # Instagram Login identifies the account through /me.
    graph = FACEBOOK_GRAPH if token.startswith("EAA") else GRAPH
    facebook = graph == FACEBOOK_GRAPH
    field = "id" if facebook else "user_id"
    path = "/" + ACCOUNT if facebook else "/me"
    profile = lookup(f"{path}?fields={field},username", token, "Проверка профиля", graph=graph)
    if str(profile.get(field)) != ACCOUNT or profile.get("username", "").lower() != USERNAME:
        raise VerificationError("Имя или ID профиля в ответе Meta не совпадает с @lubyashieboga.")
    if facebook:
        permissions = lookup("/me/permissions", token, "Проверка разрешений", graph=graph)
        if not any(row.get("permission") == "instagram_content_publish" and row.get("status") == "granted"
                   for row in permissions.get("data", [])):
            raise VerificationError("Маркер Facebook не даёт разрешения instagram_content_publish.")
    limit = lookup("/" + ACCOUNT + "/content_publishing_limit?fields=quota_usage",
                   token, "Проверка доступа к публикации", graph=graph)
    if "data" not in limit:
        raise VerificationError("Meta не подтвердила доступ к публикации.")
    return "facebook" if facebook else "instagram"


def save(token, login):
    CONFIG.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=CONFIG.parent, delete=False) as file:
        json.dump({"instagram_user_id": ACCOUNT, "expected_username": USERNAME,
                   "access_token": token, "login": login}, file)
    os.replace(file.name, CONFIG)


if __name__ == "__main__":
    if not sys.stdin.isatty():
        sys.exit("Запустите эту команду в интерактивном терминале сервера публикации.")
    try:
        while True:
            try:
                token = token_from_input(getpass.getpass("Вставьте маркер @lubyashieboga и нажмите Enter (ввод скрыт): "))
                break
            except VerificationError as error:
                print(str(error), file=sys.stderr)
        login = verify(token)
        save(token, login)
    except VerificationError as error:
        sys.exit(str(error))
    except (urllib.error.URLError, TimeoutError):
        sys.exit("Не удалось соединиться с Meta. Повторите попытку через минуту.")
    except (ValueError, OSError):
        sys.exit("Не удалось прочитать ответ Meta или сохранить маркер на сервере.")
    print("Маркер @lubyashieboga проверен и сохранён. Очередь может публиковать Reels.")
