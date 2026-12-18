#!/usr/bin/env python3
"""Familiar do Covil, bot do servidor do Lutino.

Roda sem dependências externas, usando a API REST do Discord.
O token vem da variável de ambiente DISCORD_BOT_TOKEN e nunca deve
ser gravado no repositório.

Funções:
- comandos com prefixo ! (ajuda, live, pix, clipagem, redes, regras,
  fila, so para moderação);
- boas-vindas e cargo Viajante para quem entra;
- moderação básica: convites de outros servidores e menções em massa;
- anúncios vindos da caixa de saída (outbox/*.json), usados pela
  assistente para anunciar live e cortes novos.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import signal
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "config.json"
STATE_PATH = BASE / "state" / "state.json"
LIVE_STATUS_PATH = BASE / "state" / "live_status.json"
OUTBOX = BASE / "outbox"
SENT = BASE / "sent"
FAILED = BASE / "failed"

API_BASE = "https://discord.com/api/v10"
EMBED_COLOR = 0xA010F0  # Violeta mágico da paleta do Lutino

# View Channel, Send Messages, Embed Links, Read Message History,
# Manage Messages, Manage Roles, Mention Everyone, Add Reactions.
PERMISSIONS = 268_659_776

INVITE_RE = re.compile(r"(discord\.gg/|discord(?:app)?\.com/invite/)", re.I)
CHANNEL_NAME_RE = re.compile(r"^[A-Za-z0-9_]{3,25}$")



def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"[{stamp}] {message}", flush=True)


def normalize_name(name: str) -> str:
    """'🔴ao-vivo' -> 'aovivo'; '👋boas-vindas' -> 'boasvindas'."""
    decomposed = unicodedata.normalize("NFKD", name or "")
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]", "", ascii_only.lower())


def parse_command(content: str) -> tuple[str, str] | None:
    text = (content or "").strip()
    if not text.startswith("!") or len(text) < 2:
        return None
    parts = text[1:].split(None, 1)
    command = normalize_name(parts[0])
    argument = parts[1].strip() if len(parts) > 1 else ""
    return (command, argument) if command else None


def is_invite_link(content: str) -> bool:
    return bool(INVITE_RE.search(content or ""))


def queue_add(queue: list[dict], user_id: str, name: str) -> tuple[list[dict], bool]:
    if any(item["user_id"] == user_id for item in queue):
        return queue, False
    queue.append(
        {
            "user_id": user_id,
            "name": name,
            "joined_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    return queue, True


def queue_remove(queue: list[dict], user_id: str) -> tuple[list[dict], bool]:
    kept = [item for item in queue if item["user_id"] != user_id]
    return kept, len(kept) != len(queue)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


class DiscordError(RuntimeError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise DiscordError("redirecionamento recusado em requisição autenticada")


class DiscordClient:
    def __init__(self, token: str | None = None) -> None:
        self._token = token or os.environ.get("DISCORD_BOT_TOKEN", "")
        if not self._token:
            raise DiscordError(
                "Defina a variável de ambiente DISCORD_BOT_TOKEN antes de iniciar."
            )
        self._opener = urllib.request.build_opener(NoRedirect())

    def request(self, method: str, path: str, body: dict | None = None,
                params: dict | None = None):
        url = API_BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode("utf-8") if body is not None else None

        for attempt in range(4):
            request = urllib.request.Request(url, data=data, method=method)
            request.add_header("Authorization", f"Bot {self._token}")
            request.add_header(
                "User-Agent", "DiscordBot (https://github.com/Lutinojustino/familiar-do-covil, 1.0)"
            )
            if data is not None:
                request.add_header("Content-Type", "application/json")
            try:
                with self._opener.open(request, timeout=30) as response:
                    raw = response.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", "replace")
                if exc.code == 429 and attempt < 3:
                    try:
                        retry_after = float(json.loads(raw).get("retry_after", 5))
                    except (ValueError, json.JSONDecodeError):
                        retry_after = 5.0
                    wait = min(max(retry_after, 1.0), 60.0)
                    log(f"Limite do Discord atingido; esperando {wait:.0f}s.")
                    time.sleep(wait)
                    continue
                raise DiscordError(f"{method} {path} -> HTTP {exc.code}: {raw[:300]}")
            except (
                urllib.error.URLError,
                ConnectionError,
                TimeoutError,
                OSError,
                http.client.HTTPException,
                json.JSONDecodeError,
            ) as exc:
                # Falha transitória de rede (ex.: RemoteDisconnected,
                # IncompleteRead): tenta de novo com espera curta em
                # vez de derrubar o bot.
                if attempt < 3:
                    log(f"Rede instável em {method} {path} ({exc}); tentando de novo.")
                    time.sleep(2 * (attempt + 1))
                    continue
                raise DiscordError(f"{method} {path} falhou: {exc}")
        raise DiscordError(f"{method} {path}: tentativas esgotadas")


class CovilBot:
    def __init__(self, config: dict) -> None:
        self.config = config
        self.client = DiscordClient()
        self.state = load_json(
            STATE_PATH,
            {"cursors": {}, "known_members": None, "queue": []},
        )
        self.guild_id: str | None = config.get("guild_id") or None
        self.bot_user_id: str | None = None
        self.channels: dict[str, dict] = {}
        self.roles: dict[str, dict] = {}
        self.running = True

    # ---------- infraestrutura ----------
    def save_state(self) -> None:
        save_json_atomic(STATE_PATH, self.state)

    def discover(self) -> None:
        me = self.client.request("GET", "/users/@me")
        self.bot_user_id = me["id"]
        log(f"Bot conectado como {me.get('username')} ({self.bot_user_id}).")
        if not self.guild_id:
            guilds = self.client.request("GET", "/users/@me/guilds")
            if len(guilds) == 1:
                self.guild_id = guilds[0]["id"]
                log(f"Servidor encontrado: {guilds[0].get('name')} ({self.guild_id}).")
            else:
                raise DiscordError(
                    f"Bot está em {len(guilds)} servidores; defina guild_id no config.json."
                )
        self.refresh_channels_and_roles()

    def refresh_channels_and_roles(self) -> None:
        channels = self.client.request("GET", f"/guilds/{self.guild_id}/channels")
        self.channels = {}
        for channel in channels:
            if channel.get("type") in (0, 5):  # texto e anúncios
                self.channels[normalize_name(channel.get("name", ""))] = channel
        roles = self.client.request("GET", f"/guilds/{self.guild_id}/roles")
        self.roles = {normalize_name(r.get("name", "")): r for r in roles}
        log(
            "Canais de texto: "
            + ", ".join(sorted(c.get("name", "?") for c in self.channels.values()))
        )

    def channel(self, *keys: str) -> dict | None:
        for key in keys:
            found = self.channels.get(normalize_name(key))
            if found:
                return found
        return None

    def send(self, channel_id: str, content: str = "", embed: dict | None = None,
             mention_everyone: bool = False) -> dict:
        body: dict = {
            "allowed_mentions": {
                "parse": ["everyone", "users"] if mention_everyone else ["users"]
            }
        }
        if content:
            body["content"] = content[:2000]
        if embed:
            embed.setdefault("color", EMBED_COLOR)
            embed.setdefault(
                "footer", {"text": "Covil do Lutino • Nenhum feitiço sai como o planejado"}
            )
            body["embeds"] = [embed]
        return self.client.request(
            "POST", f"/channels/{channel_id}/messages", body
        )

    def is_moderator(self, message: dict) -> bool:
        member = message.get("member") or {}
        mod_keys = {
            normalize_name(name) for name in self.config.get("moderator_roles", [])
        }
        for role_id in member.get("roles", []):
            for key, role in self.roles.items():
                if role.get("id") == role_id and key in mod_keys:
                    return True
        return False

    # ---------- comandos ----------
    def command_reply(self, command: str, argument: str, message: dict) -> None:
        channel_id = message["channel_id"]
        author = message.get("author") or {}
        mention = f"<@{author.get('id')}>"
        links = self.config["links"]

        if command in ("ajuda", "comandos", "help"):
            self.send(channel_id, embed={
                "title": "🔮 Comandos do Covil",
                "description": (
                    "**!live** — onde assistir à live\n"
                    "**!redes** — todas as redes do Lutino\n"
                    "**!pix** — apoiar pelo LivePix\n"
                    "**!clipagem** — cortes para outros streamers\n"
                    "**!regras** — regras do Covil\n"
                    "**!fila entrar** / **!fila sair** / **!fila ver** — jogar com o Lutino"
                ),
            })
        elif command == "live":
            live = load_json(LIVE_STATUS_PATH, {})
            if live.get("active"):
                self.send(channel_id, embed={
                    "title": "🔴 O Covil está aberto!",
                    "description": (
                        f"**{live.get('game', 'Live')}** ao vivo agora.\n"
                        f"📺 Twitch: {links['twitch']}\n"
                        f"▶️ YouTube: {links['youtube']}\n"
                        "Não prometo ser o melhor jogador. Prometo que vai ser divertido. 😈"
                    ),
                })
            else:
                self.send(channel_id, embed={
                    "title": "🔮 Lives do Lutino",
                    "description": (
                        f"📺 Twitch: {links['twitch']}\n"
                        f"▶️ YouTube: {links['youtube']}\n"
                        "Quando o Covil abrir, o anúncio aparece no canal de ao-vivo."
                    ),
                })
        elif command == "pix":
            self.send(channel_id, f"💜 Quer apoiar a live, {mention}? "
                                   f"Manda sua mensagem via Pix: {links['livepix']}")
        elif command == "clipagem":
            self.send(channel_id, embed={
                "title": "🎬 Clipagem do Covil",
                "description": (
                    "Você também faz live? O Lutino transforma suas lives em "
                    "cortes verticais prontos para TikTok e YouTube Shorts, "
                    "a partir de R$ 79,90. Chama no Discord para os detalhes. 🔮"
                ),
            })
        elif command in ("redes", "discord"):
            self.send(channel_id, embed={
                "title": "🔮 Redes do Lutino Mago Caótico",
                "description": (
                    f"📺 Twitch: {links['twitch']}\n"
                    f"▶️ YouTube: {links['youtube']}\n"
                    f"🎵 TikTok: {links['tiktok']}\n"
                    f"📸 Instagram: {links['instagram']}\n"
                    f"💜 Discord: {links['discord']}"
                ),
            })
        elif command == "regras":
            self.send(channel_id, f"{mention}, as regras completas estão no canal "
                                   "de regras. Resumo do Covil: respeito sempre, "
                                   "sem spam, sem divulgação sem permissão — "
                                   "quebrou a regra, vira sapo. 🐸")
        elif command == "fila":
            self.handle_queue(argument, message)
        elif command == "so":
            if not self.is_moderator(message):
                return
            target = argument.strip().lstrip("@")
            if not CHANNEL_NAME_RE.match(target):
                self.send(channel_id, "Uso: `!so nomedocanal`")
                return
            self.send(channel_id,
                      "🔮 Uma invocação poderosa entrou no Covil! "
                      f"{target} também conjura lives por aí. Segue o parceiro, "
                      f"viajante: https://twitch.tv/{target} 💜 "
                      "Nenhum feitiço sai como o planejado, mas a diversão é garantida! 😈")
        # comando desconhecido: ignora, pode ser de outro bot

    def handle_queue(self, argument: str, message: dict) -> None:
        channel_id = message["channel_id"]
        author = message.get("author") or {}
        user_id = str(author.get("id"))
        name = author.get("global_name") or author.get("username") or "viajante"
        action = normalize_name(argument.split()[0]) if argument.split() else "ver"
        queue = self.state.setdefault("queue", [])

        if action in ("entrar", "entra"):
            queue, added = queue_add(queue, user_id, name)
            self.state["queue"] = queue
            self.save_state()
            position = next(
                i + 1 for i, item in enumerate(queue) if item["user_id"] == user_id
            )
            text = (
                f"🔮 <@{user_id}> entrou na fila para jogar com o Lutino! "
                f"Posição **{position}**."
                if added else
                f"<@{user_id}>, você já está na fila, posição **{position}**. 😈"
            )
            self.send(channel_id, text)
        elif action in ("sair", "sai"):
            queue, removed = queue_remove(queue, user_id)
            self.state["queue"] = queue
            self.save_state()
            self.send(channel_id,
                      f"<@{user_id}> saiu da fila. O Covil te espera na próxima. 💜"
                      if removed else
                      f"<@{user_id}>, você não estava na fila.")
        elif action in ("ver", "lista", ""):
            if not queue:
                self.send(channel_id, "A fila está vazia, viajante. "
                                       "Usa `!fila entrar` para conjurar sua vaga. 🔮")
            else:
                lines = "\n".join(
                    f"**{i + 1}.** <@{item['user_id']}>"
                    for i, item in enumerate(queue[:20])
                )
                self.send(channel_id, embed={
                    "title": "🎮 Fila para jogar com o Lutino",
                    "description": lines,
                })
        elif action == "chamar":
            if not self.is_moderator(message):
                return
            parts = argument.split()
            count = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            called, self.state["queue"] = queue[:count], queue[count:]
            self.save_state()
            if called:
                mentions = " ".join(f"<@{item['user_id']}>" for item in called)
                self.send(channel_id,
                          f"😈 {mentions} — sua vez de entrar no Covil com o Lutino!")
            else:
                self.send(channel_id, "A fila está vazia.")
        elif action == "limpar":
            if not self.is_moderator(message):
                return
            self.state["queue"] = []
            self.save_state()
            self.send(channel_id, "Fila limpa. Novo feitiço, nova fila. 🔮")


    # ---------- mensagens e moderação ----------
    def process_message(self, message: dict) -> None:
        author = message.get("author") or {}
        if author.get("bot") or str(author.get("id")) == str(self.bot_user_id):
            return
        content = message.get("content") or ""
        moderator = self.is_moderator(message)

        if not moderator and (
            is_invite_link(content) or len(message.get("mentions") or []) >= 6
        ):
            try:
                self.client.request(
                    "DELETE",
                    f"/channels/{message['channel_id']}/messages/{message['id']}",
                )
                self.send(
                    message["channel_id"],
                    f"🐸 <@{author.get('id')}>, divulgação e menção em massa "
                    "não são permitidas no Covil sem permissão da moderação.",
                )
                log(f"Mensagem de {author.get('username')} removida pela moderação.")
            except DiscordError as exc:
                log(f"Moderação falhou: {exc}")
            return

        parsed = parse_command(content)
        if parsed:
            self.command_reply(parsed[0], parsed[1], message)

    def poll_messages(self) -> None:
        watched = []
        for key, channel in self.channels.items():
            if key in {
                "chatgeral", "gameplay", "clips", "boasvindas",
            } or "fila" in key or "jogar" in key:
                watched.append(channel)
        cursors = self.state.setdefault("cursors", {})
        for channel in watched:
            channel_id = channel["id"]
            try:
                messages = self.client.request(
                    "GET", f"/channels/{channel_id}/messages", params={"limit": 20}
                )
            except DiscordError as exc:
                log(f"Leitura de #{channel.get('name')} falhou: {exc}")
                continue
            if not messages:
                continue
            newest = max(int(m["id"]) for m in messages)
            cursor = cursors.get(channel_id)
            if cursor is None:
                cursors[channel_id] = str(newest)
                self.save_state()
                continue
            fresh = sorted(
                (m for m in messages if int(m["id"]) > int(cursor)),
                key=lambda m: int(m["id"]),
            )
            for message in fresh:
                try:
                    self.process_message(message)
                except DiscordError as exc:
                    log(f"Erro ao processar mensagem: {exc}")
                cursors[channel_id] = message["id"]
                self.save_state()

    # ---------- boas-vindas ----------
    def list_members(self) -> list[dict]:
        members: list[dict] = []
        after = "0"
        while True:
            batch = self.client.request(
                "GET", f"/guilds/{self.guild_id}/members",
                params={"limit": 1000, "after": after},
            )
            if not batch:
                break
            members.extend(batch)
            if len(batch) < 1000:
                break
            after = batch[-1]["user"]["id"]
        return members

    def poll_members(self) -> None:
        try:
            members = self.list_members()
        except DiscordError as exc:
            log(f"Leitura de membros falhou: {exc}")
            return
        current = {
            str(m["user"]["id"]): m
            for m in members
            if not m.get("user", {}).get("bot")
        }
        known = self.state.get("known_members")
        if known is None:
            self.state["known_members"] = sorted(current)
            self.save_state()
            log(f"Membros atuais registrados ({len(current)}); sem boas-vindas retroativas.")
            return
        newcomers = [current[uid] for uid in current if uid not in set(known)]
        welcome_channel = self.channel("boas-vindas", "chat-geral")
        viajante = self.roles.get(normalize_name(self.config.get("welcome_role", "Viajante")))
        for member in newcomers:
            user_id = str(member["user"]["id"])
            if viajante:
                try:
                    self.client.request(
                        "PUT",
                        f"/guilds/{self.guild_id}/members/{user_id}/roles/{viajante['id']}",
                    )
                except DiscordError as exc:
                    log(f"Não consegui dar o cargo Viajante a {user_id}: {exc}")
            if welcome_channel:
                try:
                    self.send(welcome_channel["id"], embed={
                        "title": "🔮 Um viajante entrou no Covil!",
                        "description": (
                            f"Salve, <@{user_id}>! Você acabou de entrar no Covil "
                            "do Lutino, o Mago Caótico. 😈\n\n"
                            "Dá uma olhada nas regras, usa `!ajuda` para ver os "
                            "comandos e `!fila entrar` para jogar com o Lutino.\n"
                            "Nenhum feitiço vai sair como o planejado — mas a "
                            "diversão é garantida. 💜"
                        ),
                    })
                except DiscordError as exc:
                    log(f"Boas-vindas falhou para {user_id}: {exc}")
        self.state["known_members"] = sorted(current)
        self.save_state()

    # ---------- anúncios da assistente ----------
    def poll_outbox(self) -> None:
        OUTBOX.mkdir(parents=True, exist_ok=True)
        for path in sorted(OUTBOX.glob("*.json")):
            payload = load_json(path, None)
            try:
                if not isinstance(payload, dict):
                    raise DiscordError("arquivo de anúncio inválido")
                channel = self.channel(payload.get("channel", "ao-vivo"))
                if channel is None:
                    self.refresh_channels_and_roles()
                    channel = self.channel(payload.get("channel", "ao-vivo"))
                if channel is None:
                    raise DiscordError(f"canal não encontrado: {payload.get('channel')}")
                embed = None
                if payload.get("title") or payload.get("description"):
                    embed = {
                        "title": payload.get("title", ""),
                        "description": payload.get("description", ""),
                    }
                    if payload.get("url"):
                        embed["url"] = payload["url"]
                    if payload.get("image"):
                        embed["image"] = {"url": payload["image"]}
                result = self.send(
                    channel["id"],
                    content=payload.get("content", ""),
                    embed=embed,
                    mention_everyone=bool(payload.get("mention_everyone")),
                )
                SENT.mkdir(parents=True, exist_ok=True)
                save_json_atomic(
                    SENT / (path.stem + ".result.json"),
                    {"message_id": result.get("id"), "channel": channel.get("name")},
                )
                path.replace(SENT / path.name)
                log(f"Anúncio publicado em #{channel.get('name')}.")
            except Exception as exc:  # mantém o bot vivo e registra a falha
                FAILED.mkdir(parents=True, exist_ok=True)
                (FAILED / (path.stem + ".error.txt")).write_text(
                    str(exc), encoding="utf-8"
                )
                path.replace(FAILED / path.name)
                log(f"Anúncio {path.name} falhou: {exc}")

    # ---------- laço principal ----------
    def run(self, once: bool = False) -> None:
        self.discover()
        last_members = 0.0
        last_refresh = time.time()
        while self.running:
            try:
                self.poll_outbox()
                self.poll_messages()
            except Exception as exc:  # uma rodada ruim não derruba o bot
                log(f"Rodada falhou, seguindo na próxima: {exc}")
            now = time.time()
            if now - last_members >= 60:
                try:
                    self.poll_members()
                except Exception as exc:
                    log(f"Leitura de membros falhou, seguindo: {exc}")
                last_members = now
            if now - last_refresh >= 600:
                try:
                    self.refresh_channels_and_roles()
                except Exception as exc:
                    log(f"Atualização de canais falhou: {exc}")
                last_refresh = now
            if once:
                break
            time.sleep(self.config.get("poll_seconds", 5))


def main() -> int:
    parser = argparse.ArgumentParser(description="Familiar do Covil, bot do servidor do Lutino")
    parser.add_argument("--check", action="store_true",
                        help="valida a configuração sem conectar no Discord")
    parser.add_argument("--once", action="store_true",
                        help="conecta, faz uma rodada e sai")
    args = parser.parse_args()

    config = load_json(CONFIG_PATH, None)
    if not isinstance(config, dict) or "links" not in config:
        print("config.json inválido ou ausente.", file=sys.stderr)
        return 2
    if args.check:
        print("Configuração ok.")
        print(f"Permissões do convite: {PERMISSIONS}")
        print("Comandos: !ajuda !live !pix !clipagem !redes !regras !fila !so")
        return 0

    try:
        bot = CovilBot(config)
    except DiscordError as exc:
        log(f"Erro fatal: {exc}")
        return 1

    def stop(signum, frame):  # noqa: ANN001
        bot.running = False
        log("Encerrando o bot do Covil.")

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        bot.run(once=args.once)
    except DiscordError as exc:
        log(f"Erro fatal: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
