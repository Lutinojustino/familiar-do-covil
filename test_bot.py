#!/usr/bin/env python3
"""Testes das funções puras do bot (sem conectar no Discord)."""

import bot


def main() -> None:
    assert bot.normalize_name("🔴ao-vivo") == "aovivo"
    assert bot.normalize_name("👋boas-vindas") == "boasvindas"
    assert bot.normalize_name("🎥vídeos-novos") == "videosnovos"
    assert bot.normalize_name("🧙 Mago Caótico") == "magocaotico"

    assert bot.parse_command("!live") == ("live", "")
    assert bot.parse_command("!fila entrar") == ("fila", "entrar")
    assert bot.parse_command("!so parceiro") == ("so", "parceiro")
    assert bot.parse_command("oi, viajante") is None
    assert bot.parse_command("!") is None

    assert bot.is_invite_link("entra aqui discord.gg/abc123")
    assert bot.is_invite_link("https://discord.com/invite/abc123")
    assert not bot.is_invite_link("https://twitch.tv/lutinojustino")

    queue, added = bot.queue_add([], "1", "Viajante Um")
    assert added and len(queue) == 1
    queue, added = bot.queue_add(queue, "1", "Viajante Um")
    assert not added and len(queue) == 1
    queue, added = bot.queue_add(queue, "2", "Viajante Dois")
    assert added and [q["user_id"] for q in queue] == ["1", "2"]
    queue, removed = bot.queue_remove(queue, "1")
    assert removed and [q["user_id"] for q in queue] == ["2"]

    assert bot.PERMISSIONS == 268_659_776
    print("Todos os testes passaram.")


if __name__ == "__main__":
    main()
