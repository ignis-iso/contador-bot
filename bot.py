"""O Contador — bot que gerencia o jogo de contagem em tópicos "contando <romano>"."""
from __future__ import annotations

import asyncio
import hashlib
import math
import unicodedata
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import tasks

import game

ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "state.json"
INACTIVITY = timedelta(hours=float(os.environ.get("CONTADOR_HORAS", "24")))
WRONG = "❌"
PALINDROME = "🪞"  # palíndromo de 2+ dígitos
PRIME = "💎"       # primo
BINARY = "🔢"      # só dígitos 0 e 1 (1, 10, 11, 100...)
ASCENDING = "📈"   # sequência crescente acima de 100 (123, 1234...)
DESCENDING = "📉"  # sequência decrescente acima de 100 (321, 4321...)
RECORD = "🏆"      # passou o maior contando anterior
LEGEND = "👑"      # passou o recorde do outro servidor
LEGEND_RECORD = 6483  # contando XIV do outro servidor

# reações que viram estatística por pessoa no placar
STATS = [  # (chave, emoji): colunas do placar detalhado, na ordem
    ("palindrome", PALINDROME),
    ("prime", PRIME),
    ("binary", BINARY),
    ("ascending", ASCENDING),
    ("descending", DESCENDING),
]
_STAT_BY_EMOJI = {emoji: key for key, emoji in STATS}


def tally(stats: dict, user_id: int, emojis: list[str]) -> bool:
    """Soma em stats as reações especiais que o número de user_id ganhou."""
    changed = False
    for emoji in emojis:
        if key := _STAT_BY_EMOJI.get(emoji):
            u = stats.setdefault(str(user_id), {})
            u[key] = u.get(key, 0) + 1
            changed = True
    return changed


EMOJI_LEGEND = "\n".join([
    f"{WRONG} mensagem inválida (não é só o número, número errado ou mesma pessoa duas vezes)",
    f"{PALINDROME} palíndromo de 2+ dígitos (11, 22, 101…)",
    f"{PRIME} número primo (2, 3, 5, 7, 11…)",
    f"{BINARY} só dígitos 0 e 1 (1, 10, 11, 100…)",
    f"{ASCENDING} sequência crescente (123, 234, 1234…)",
    f"{DESCENDING} sequência decrescente (210, 321, 4321…)",
    f"{RECORD} passou o maior contando anterior deste servidor",
    f"{LEGEND} passou o recorde de {LEGEND_RECORD} do contando XIV do outro servidor",
])
SCOREBOARD_NAME = "placar"

log = logging.getLogger("contador")


# --------------------------------------------------------------------------- estado

def load_env() -> None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def default_state() -> dict:
    return {
        "game": None,        # {thread_id, number, count, last_user_id, last_message_id, last_at}
        "scoreboard": None,  # {thread_id, message_id}
        "scores": {},        # {user_id(str): pontos}
        "history": [],       # [{game, winner_id, points, ended_at}]
        "stats": None,       # {user_id: {palindrome, prime, binary}}; None = recontar
        "pending_next": None,  # {number, parent_id, old_thread_id, message_id} até clicarem no botão
    }


def load_state() -> dict:
    if STATE_FILE.exists():
        return {**default_state(), **json.loads(STATE_FILE.read_text())}
    return default_state()


def save_state(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False))
    tmp.replace(STATE_FILE)


# --------------------------------------------------------------------------- bot

def health_bar(frac: float, size: int = 10) -> str:
    """Barra de vida: verde acima de 50%, amarela até 25%, vermelha abaixo."""
    frac = min(1.0, max(0.0, frac))
    filled = math.ceil(frac * size)  # só esvazia de vez quando o tempo acaba
    color = "🟩" if frac > 0.5 else "🟨" if frac > 0.25 else "🟥"
    return color * filled + "⬛" * (size - filled)


def text_width(text: str) -> int:
    """Largura aproximada em fonte monoespaçada (emoji/CJK ocupam 2)."""
    w = 0
    for ch in text:
        if unicodedata.combining(ch) or ch in "\u200d\ufe0f":
            continue
        w += 2 if unicodedata.east_asian_width(ch) in "WF" else 1
    return w


def fit(text: str, width: int) -> str:
    """Corta e completa com espaços até `width` colunas."""
    out, w = "", 0
    for ch in text:
        cw = text_width(ch)
        if w + cw > width:
            break
        out, w = out + ch, w + cw
    return out + " " * (width - w)


def stats_table(users: list[str], stats: dict, names: dict[str, str], total) -> str:
    """Tabela em bloco de código: nome + uma coluna por categoria + total."""
    rows = [(names.get(u, f"…{u[-4:]}").replace("`", "'"), u) for u in users]
    name_w = min(14, max(text_width(n) for n, _ in rows))
    col = 4
    head = " " * name_w + "".join(" " * (col - 2) + emoji for _, emoji in STATS) + " " * (col - 1) + "Σ"
    lines = [head]
    for name, u in rows:
        nums = "".join(str(stats.get(u, {}).get(key, 0)).rjust(col) for key, _ in STATS)
        lines.append(fit(name, name_w) + nums + str(total(u)).rjust(col))
    return "```\n" + "\n".join(lines) + "\n```"


NEXT_ID = "contador:proximo"


class NextGameView(discord.ui.View):
    """View persistente: qualquer um pode clicar para abrir o próximo contando."""

    def __init__(self, label: str = "Criar próximo contando") -> None:
        super().__init__(timeout=None)
        self.create.label = label

    @discord.ui.button(label="Criar próximo contando", emoji="🔢",
                       style=discord.ButtonStyle.primary, custom_id=NEXT_ID)
    async def create(self, inter: discord.Interaction, button: discord.ui.Button) -> None:
        await bot.create_next(inter)


class Contador(discord.Client):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.state = load_state()
        self.lock = asyncio.Lock()
        self.ready_once = False

    async def setup_hook(self) -> None:
        self.tree.add_command(admin)
        self.add_view(NextGameView())  # botão continua funcionando após reiniciar

    async def on_ready(self) -> None:
        log.info("Conectado como %s", self.user)
        if self.ready_once:
            return
        self.ready_once = True
        asyncio.create_task(self.sync_commands())  # em paralelo: não trava o jogo
        await self.catch_up()
        self.deadline_loop.start()
        self.presence_loop.start()
        log.info("loops iniciados")
        if self.state["stats"] is None:
            async with self.lock:
                try:
                    await self.recount_stats()
                except Exception:
                    log.exception("falha ao recontar estatísticas")
        await self.update_scoreboard()  # reflete mudanças de layout após atualizar o bot
        log.info("placar atualizado")

    # ---- status (presença) ----

    def presence_text(self) -> tuple[str, str | None]:
        """(linha de cima, linha de baixo) da atividade."""
        g, pend = self.state["game"], self.state.get("pending_next")
        if g:
            name = game.thread_name(g["number"])
            if not g.get("last_at"):
                return f"{name}: esperando o 1", None
            left = datetime.fromisoformat(g["last_at"]) + INACTIVITY - datetime.now(timezone.utc)
            mins = max(0, int(left.total_seconds() // 60))
            bar = health_bar(left / INACTIVITY)
            return f"{name}: {g['count']}", f"{bar} {mins // 60}h{mins % 60:02d}"
        if pend:
            return f"💀 aguardando o {game.thread_name(pend['number'])}", None
        return "sem jogo ativo", None

    # bots não têm contagem regressiva nativa: o texto é reescrito a cada minuto.
    # O loop de 15s agrupa as mudanças para respeitar o limite de presença do Discord.
    @tasks.loop(seconds=15)
    async def presence_loop(self) -> None:
        name, state = self.presence_text()
        if (name, state) != getattr(self, "_presence", None):
            await self.change_presence(activity=discord.Activity(
                type=discord.ActivityType.watching, name=name, state=state))
            self._presence = (name, state)
            log.info("presença: %s | %s", name, state)
        await self.update_description()

    def schedule_scoreboard(self, delay: float = 2.0) -> None:
        """Atualiza o placar logo após uma reação especial, agrupando rajadas numa edição só."""
        task = getattr(self, "_scoreboard_task", None)
        if task and not task.done():
            return  # já tem uma atualização agendada; ela vai pegar esta mudança também

        async def run() -> None:
            await asyncio.sleep(delay)
            await self.update_scoreboard()
            log.info("placar de especiais atualizado")

        self._scoreboard_task = asyncio.create_task(run())

    async def contando_threads(self) -> dict[int, discord.Thread]:
        """{número do jogo: tópico} de todos os "contando <romano>" (ativos e arquivados)."""
        g, pend = self.state["game"], self.state.get("pending_next")
        parent_id = None
        if g:
            t = await self.get_thread(g["thread_id"])
            parent_id = t.parent_id if t else None
        elif pend:
            parent_id = pend["parent_id"]
        if parent_id is None:
            raise RuntimeError("não sei em qual canal ficam os contandos")
        parent = self.get_channel(parent_id) or await self.fetch_channel(parent_id)
        found: dict[int, discord.Thread] = {}
        for t in parent.threads:
            if (n := game.parse_thread_name(t.name)) is not None:
                found[n] = t
        async for t in parent.archived_threads(limit=None):
            if (n := game.parse_thread_name(t.name)) is not None:
                found.setdefault(n, t)
        return found

    async def recount_stats(self) -> int:
        """Relê todos os tópicos "contando <romano>" e refaz as estatísticas."""
        stats: dict = {}
        scanned = 0
        for number, t in (await self.contando_threads()).items():
            count, last = 0, None
            async for m in t.history(limit=None, oldest_first=True):
                if m.author.bot:
                    continue
                if game.check(m.content, m.author.id, count, last) is not None:
                    u = stats.setdefault(str(m.author.id), {})
                    u["errors"] = u.get("errors", 0) + 1
                    continue
                count, last = count + 1, m.author.id
                tally(stats, m.author.id, self.special_reactions(count, number))
            scanned += 1
        self.state["stats"] = stats
        save_state(self.state)
        log.info("estatísticas recontadas em %d tópicos", scanned)
        return scanned

    def description_text(self) -> str:
        g, pend = self.state["game"], self.state.get("pending_next")
        lines = ["Gerencio os contandos 🔢"]
        if g:
            thread = self.get_channel(g["thread_id"])
            guild_id = thread.guild.id if thread else None
            if guild_id:
                # o link puro vira etiqueta "servidor › tópico" no perfil;
                # [texto](link) e <#id> não funcionam na descrição
                lines.append(f"Contando atual:\nhttps://discord.com/channels/{guild_id}/{g['thread_id']}")
        elif pend:
            lines.append(f"Aguardando alguém criar o {game.thread_name(pend['number'])}")
        return "\n".join(lines)

    async def update_description(self) -> None:
        """Descrição do perfil com o link do contando atual (só muda quando o jogo muda)."""
        text = self.description_text()
        if text == getattr(self, "_description", None):
            return
        try:
            app = await self.application_info()
            if app.description != text:
                await app.edit(description=text)
                log.info("descrição: %s", text.replace("\n", " | "))
            self._description = text
        except discord.HTTPException:
            log.exception("falha ao editar a descrição")
            self._description = text  # não tenta de novo a cada 15s

    async def sync_commands(self) -> None:
        """Registra os comandos por servidor, mas só quando mudaram (o Discord limita syncs)."""
        cache = ROOT / ".commands_sync.json"
        try:
            done = json.loads(cache.read_text())
        except (FileNotFoundError, ValueError):
            done = {}
        for g in self.guilds:
            self.tree.copy_global_to(guild=g)
            payload = [c.to_dict(self.tree) for c in self.tree.get_commands(guild=g)]
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            if done.get(str(g.id)) == digest:
                continue
            try:
                await self.tree.sync(guild=g)
                done[str(g.id)] = digest
                cache.write_text(json.dumps(done))
                log.info("comandos sincronizados em %s", g.name)
            except discord.HTTPException:
                log.exception("falha ao sincronizar comandos em %s", g.name)

    # ---- helpers ----

    async def get_thread(self, thread_id: int) -> discord.Thread | None:
        ch = self.get_channel(thread_id)
        if ch is None:
            try:
                ch = await self.fetch_channel(thread_id)
            except (discord.NotFound, discord.Forbidden):
                return None
        return ch if isinstance(ch, discord.Thread) else None

    async def ensure_open(self, thread: discord.Thread) -> None:
        if thread.archived:
            await thread.edit(archived=False)

    # ---- contagem ----

    async def on_message(self, message: discord.Message) -> None:
        g = self.state["game"]
        if not g or message.author.bot or message.channel.id != g["thread_id"]:
            return
        async with self.lock:
            await self.process(message)

    async def process(self, message: discord.Message) -> None:
        g = self.state["game"]
        reason = game.check(message.content, message.author.id, g["count"], g["last_user_id"])
        if reason is None:
            await self.accept(message, message.created_at)
        else:
            if self.state["stats"] is not None:
                u = self.state["stats"].setdefault(str(message.author.id), {})
                u["errors"] = u.get("errors", 0) + 1
                save_state(self.state)
                self.schedule_scoreboard()
            try:
                await message.add_reaction(WRONG)
            except discord.HTTPException:
                log.exception("não consegui reagir à mensagem %s", message.id)

    async def accept(self, message: discord.Message, at: datetime) -> None:
        """Conta a mensagem como o próximo número válido e põe as reações especiais."""
        g = self.state["game"]
        g["count"] += 1
        g["last_user_id"] = message.author.id
        g["last_message_id"] = message.id
        g["last_at"] = at.isoformat()
        special = self.special_reactions(g["count"], g["number"])
        stats = self.state["stats"]
        if stats is not None and tally(stats, message.author.id, special):
            self.schedule_scoreboard()
        if any(str(r.emoji) == WRONG and r.me for r in message.reactions):
            # estava errada e foi editada para o número certo: desfaz o erro
            try:
                await message.remove_reaction(WRONG, self.user)
            except discord.HTTPException:
                log.exception("não consegui tirar o ❌ de %s", message.id)
            u = (stats or {}).get(str(message.author.id), {})
            if u.get("errors"):
                u["errors"] -= 1
                if not u["errors"]:
                    del u["errors"]
                self.schedule_scoreboard()
        save_state(self.state)
        for emoji in special:
            try:
                await message.add_reaction(emoji)
            except discord.HTTPException:
                log.exception("não consegui reagir à mensagem %s", message.id)

    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        """Mensagem com ❌ editada para o número certo: tira o ❌ e conta normalmente."""
        g = self.state["game"]
        if not g or payload.channel_id != g["thread_id"] or "content" not in payload.data:
            return
        # só vale se ninguém contou depois dela; senão a sequência já seguiu em frente
        if g.get("last_message_id") and payload.message_id < g["last_message_id"]:
            return
        async with self.lock:
            thread = await self.get_thread(g["thread_id"])
            if thread is None:
                return
            try:
                message = await thread.fetch_message(payload.message_id)
            except discord.HTTPException:
                return
            if message.author.bot:
                return
            marked = any(str(r.emoji) == WRONG and r.me for r in message.reactions)
            if not marked:
                return
            if game.check(message.content, message.author.id, g["count"], g["last_user_id"]) is not None:
                return
            await self.accept(message, message.edited_at or datetime.now(timezone.utc))
            log.info("edição corrigiu a mensagem %s: contagem em %d", message.id, g["count"])

    def special_reactions(self, n: int, game_number: int) -> list[str]:
        out = []
        if game.is_palindrome(n):
            out.append(PALINDROME)
        if game.is_prime(n):
            out.append(PRIME)
        if game.is_binary(n):
            out.append(BINARY)
        seq = game.sequence_direction(n)
        if seq:
            out.append(ASCENDING if seq > 0 else DESCENDING)
        best = max((h["points"] for h in self.state["history"] if h["game"] < game_number),
                   default=None)
        if best is not None and n == best + 1:  # acabou de passar o recorde
            out.append(RECORD)
        if n == LEGEND_RECORD + 1:
            out.append(LEGEND)
        return out

    async def resync(self) -> tuple[int, int, int]:
        """Relê o contando atual como ele está agora e refaz a contagem e as reações.
        Use com self.lock. Retorna (contagem antiga, contagem nova, reações corrigidas)."""
        g = self.state["game"]
        thread = await self.get_thread(g["thread_id"])
        if thread is None:
            raise RuntimeError("não consigo acessar o tópico do jogo")
        old = g["count"]
        all_special = {PALINDROME, PRIME, BINARY, ASCENDING, DESCENDING, RECORD, LEGEND}
        count, last, last_msg, fixed = 0, None, None, 0
        async for m in thread.history(limit=None, oldest_first=True):
            if m.author.bot:
                continue
            mine = {str(r.emoji) for r in m.reactions if r.me}
            if game.check(m.content, m.author.id, count, last) is None:
                count, last, last_msg = count + 1, m.author.id, m
                want = set(self.special_reactions(count, g["number"]))
            else:
                want = {WRONG}
            for emoji in (mine & (all_special | {WRONG})) - want:
                await m.remove_reaction(emoji, self.user)
                fixed += 1
            for emoji in want - mine:
                await m.add_reaction(emoji)
                fixed += 1
        g["count"] = count
        g["last_user_id"] = last
        g["last_message_id"] = last_msg.id if last_msg else None
        g["last_at"] = (last_msg.edited_at or last_msg.created_at).isoformat() if last_msg else None
        save_state(self.state)
        await self.recount_stats()  # erros e especiais mudam junto
        self.schedule_scoreboard()
        log.info("ressincronizado: %d -> %d, %d reações corrigidas", old, count, fixed)
        return old, count, fixed

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await self._deleted(payload.channel_id, {payload.message_id})

    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        await self._deleted(payload.channel_id, payload.message_ids)

    async def _deleted(self, channel_id: int, ids: set[int]) -> None:
        """Apagaram o último número válido: volta a contagem para o que está visível."""
        g = self.state["game"]
        if not g or channel_id != g["thread_id"] or g.get("last_message_id") not in ids:
            return
        async with self.lock:
            try:
                await self.resync()
            except Exception:
                log.exception("falha ao ressincronizar após mensagem apagada")

    async def catch_up(self) -> None:
        """Processa mensagens que chegaram enquanto o bot estava offline."""
        g = self.state["game"]
        if not g:
            return
        thread = await self.get_thread(g["thread_id"])
        if thread is None:
            log.warning("tópico do jogo %s não encontrado", g["thread_id"])
            return
        if g.get("last_message_id"):
            try:
                await thread.fetch_message(g["last_message_id"])
            except discord.NotFound:  # o último número foi apagado com o bot offline
                async with self.lock:
                    await self.resync()
        after = discord.Object(g["last_message_id"]) if g.get("last_message_id") else None
        async with self.lock:
            n = 0
            async for m in thread.history(limit=None, after=after, oldest_first=True):
                if not m.author.bot:
                    await self.process(m)
                    n += 1
        log.info("catch-up: %d mensagens processadas, contagem em %d", n, g["count"])

    @tasks.loop(seconds=30)
    async def deadline_loop(self) -> None:
        g = self.state["game"]
        if not g or g["count"] == 0 or not g.get("last_at"):
            return
        if datetime.now(timezone.utc) - datetime.fromisoformat(g["last_at"]) >= INACTIVITY:
            async with self.lock:
                await self.end_game(reason="timeout")

    @deadline_loop.error
    async def deadline_error(self, exc: BaseException) -> None:
        log.exception("erro no loop de prazo", exc_info=exc)
        self.deadline_loop.restart()

    async def end_game(self, reason: str) -> str:
        """Encerra o jogo atual, dá os pontos, tranca o tópico e abre o próximo."""
        g = self.state["game"]
        thread = await self.get_thread(g["thread_id"])
        winner, points = g["last_user_id"], g["count"]

        if winner and points:
            key = str(winner)
            self.state["scores"][key] = self.state["scores"].get(key, 0) + points
            self.state["history"].append({
                "game": g["number"], "winner_id": winner, "points": points,
                "ended_at": datetime.now(timezone.utc).isoformat(),
            })
            name = game.thread_name(g["number"])
            head = (f"💀 **O {name} morreu!** {int(INACTIVITY.total_seconds() // 3600)} horas "
                    "sem ninguém contar."
                    if reason == "timeout" else f"🛑 **O {name} foi encerrado por um moderador.**")
            text = (f"{head}\n🏆 Vencedor: <@{winner}>, com o último número (**{points}**), "
                    f"ganha **{points} pontos**.")
        else:
            text = "🛑 **Jogo encerrado** sem nenhuma contagem válida."

        self.state["game"] = None
        save_state(self.state)
        await self.update_scoreboard()

        if thread is None:
            return text + "\n(Não achei o tópico do jogo para anunciar.)"

        sb = self.state["scoreboard"]
        if sb:
            text += f"\n📊 Placar: <#{sb['thread_id']}>"
        next_name = game.thread_name(g["number"] + 1)
        view = NextGameView(label=f"Criar {next_name}")
        if sb:
            view.add_item(discord.ui.Button(
                label="Ver placar", emoji="📊",
                url=f"https://discord.com/channels/{thread.guild.id}/{sb['thread_id']}"))
        try:
            await self.ensure_open(thread)
            msg = await thread.send(text, view=view,
                                    allowed_mentions=discord.AllowedMentions(users=True))
            # trancado, mas não arquivado: o botão continua clicável
            await thread.edit(locked=True)
        except discord.HTTPException:
            log.exception("falha ao anunciar/trancar o tópico %s", thread.id)
            return text
        self.state["pending_next"] = {
            "number": g["number"] + 1, "parent_id": thread.parent_id,
            "old_thread_id": thread.id, "message_id": msg.id,
        }
        save_state(self.state)
        return text + f"\nO botão para criar o **{next_name}** está no tópico."

    async def create_next(self, inter: discord.Interaction) -> None:
        """Clique no botão 'Criar contando N'."""
        await inter.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            g, pend = self.state["game"], self.state.get("pending_next")
            if g:
                return await inter.followup.send(
                    f"O jogo atual já é <#{g['thread_id']}>.", ephemeral=True)
            if not pend:
                return await inter.followup.send("Não há jogo para criar.", ephemeral=True)
            parent = self.get_channel(pend["parent_id"]) or await self.fetch_channel(pend["parent_id"])
            new = await self.start_game(parent, pend["number"])
            self.state["pending_next"] = None
            save_state(self.state)
        await self.update_scoreboard()

        # troca o botão por um link pro novo tópico e arquiva o antigo
        done = discord.ui.View()
        done.add_item(discord.ui.Button(label=f"Ir para {new.name}", emoji="➡️", url=new.jump_url))
        try:
            await inter.message.edit(view=done)
        except discord.HTTPException:
            pass
        old = await self.get_thread(pend["old_thread_id"])
        if old is not None:
            try:
                await old.edit(locked=True, archived=True)
            except discord.HTTPException:
                pass
        await new.send(f"Criado por {inter.user.mention}.",
                       allowed_mentions=discord.AllowedMentions.none())
        await inter.followup.send(f"Pronto: {new.mention}", ephemeral=True)

    async def start_game(self, parent: discord.abc.GuildChannel, number: int) -> discord.Thread:
        name = game.thread_name(number)
        intro = (f"🔢 **{name}** começou! Mandem **1**.\n"
                 "• Só o número na mensagem.\n"
                 "• Ninguém manda duas vezes seguidas.\n"
                 f"• Depois de {int(INACTIVITY.total_seconds() // 3600)}h sem contagem, todos perdem "
                 "e quem mandou o último número ganha esse número em pontos.\n\n"
                 f"**Legenda**\n{EMOJI_LEGEND}")
        if isinstance(parent, discord.ForumChannel):
            thread = (await parent.create_thread(name=name, content=intro,
                                                 auto_archive_duration=10080)).thread
        else:
            thread = await parent.create_thread(name=name, type=discord.ChannelType.public_thread,
                                                auto_archive_duration=10080)
            await thread.send(intro)
        self.state["game"] = {
            "thread_id": thread.id, "number": number, "count": 0,
            "last_user_id": None, "last_message_id": None, "last_at": None,
        }
        save_state(self.state)
        return thread

    # ---- placar ----

    def scoreboard_embeds(self, names: dict[str, str] | None = None) -> list[discord.Embed]:
        """Três embeds na mesma mensagem: pontos, especiais e erros."""
        scores, stats = self.state["scores"], self.state["stats"] or {}
        medals = {0: "🥇", 1: "🥈", 2: "🥉"}
        now = datetime.now(timezone.utc)

        # --- simples: só pontos
        ranked = sorted(scores, key=lambda u: (-scores[u], u))
        simple = discord.Embed(
            title="🏆 Placar da contagem", color=0xF1C40F,
            description="\n".join(f"{medals.get(i, f'`{i + 1}.`')} <@{u}> — **{scores[u]}**"
                                   for i, u in enumerate(ranked)) or "_Ninguém pontuou ainda._")
        if self.state["history"]:
            recent = self.state["history"][-5:][::-1]
            simple.add_field(name="Últimos jogos", inline=False, value="\n".join(
                f"contando {game.to_roman(h['game'])}: <@{h['winner_id']}> +{h['points']}"
                for h in recent))
        g = self.state["game"]
        if g:
            simple.add_field(name="Jogo atual", inline=False,
                             value=f"<#{g['thread_id']}> — contagem em **{g['count']}**")

        # --- detalhado: números especiais por pessoa
        total = lambda u: sum(stats.get(u, {}).get(k, 0) for k, _ in STATS)
        users = sorted((u for u in set(scores) | set(stats) if total(u) or u in scores),
                       key=lambda u: (-total(u), -scores.get(u, 0), u))
        detailed = discord.Embed(title="📊 Placar de especiais", color=0x5865F2,
                                 description=stats_table(users, stats, names or {}, total)
                                 if users else "_Nada contado ainda._",
                                 timestamp=now)
        leaders = []
        for key, emoji in STATS:
            best = max(users, key=lambda u: stats.get(u, {}).get(key, 0), default=None)
            n = stats.get(best, {}).get(key, 0) if best else 0
            if n:
                leaders.append(f"{emoji} <@{best}> ({n})")
        if leaders:
            detailed.add_field(name="Líderes", inline=False, value="\n".join(leaders))
        detailed.add_field(name="Legenda", inline=False, value=EMOJI_LEGEND)
        detailed.set_footer(text="Atualizado")

        # --- erros: mensagens que levaram ❌
        errors = sorted(((u, s.get("errors", 0)) for u, s in stats.items() if s.get("errors")),
                        key=lambda x: (-x[1], x[0]))
        mistakes = discord.Embed(
            title=f"{WRONG} Placar de erros", color=0xED4245,
            description="\n".join(f"`{i + 1}.` <@{u}> — **{n}**" for i, (u, n) in enumerate(errors))
            or "_Ninguém errou desde que comecei a contar._")
        return [simple, detailed, mistakes]

    async def display_names(self, guild: discord.Guild) -> dict[str, str]:
        """Apelido no servidor de quem aparece no placar (cache de 1h por pessoa)."""
        cache = self.__dict__.setdefault("_names", {})
        now = datetime.now(timezone.utc)
        uids = set(self.state["scores"]) | set(self.state["stats"] or {})
        for uid in uids:
            hit = cache.get(uid)
            if hit and now - hit[1] < timedelta(hours=1):
                continue
            name = None
            try:
                name = (await guild.fetch_member(int(uid))).display_name
            except discord.NotFound:  # saiu do servidor
                try:
                    u = await self.fetch_user(int(uid))
                    name = u.global_name or u.name
                except discord.HTTPException:
                    pass
            except discord.HTTPException:
                pass
            if name:
                cache[uid] = (name, now)
        return {uid: v[0] for uid, v in cache.items()}

    async def update_scoreboard(self) -> None:
        sb = self.state["scoreboard"]
        if not sb:
            return
        thread = await self.get_thread(sb["thread_id"])
        if thread is None:
            log.warning("tópico do placar sumiu")
            return
        try:
            await self.ensure_open(thread)
            embeds = self.scoreboard_embeds(await self.display_names(thread.guild))
            try:
                msg = await thread.fetch_message(sb["message_id"])
                await msg.edit(embeds=embeds)
            except discord.NotFound:
                msg = await thread.send(embeds=embeds)
                sb["message_id"] = msg.id
                save_state(self.state)
        except discord.HTTPException:
            log.exception("falha ao atualizar o placar")

    async def create_scoreboard(self, parent: discord.abc.GuildChannel) -> discord.Thread:
        embeds = self.scoreboard_embeds(await self.display_names(parent.guild))
        if isinstance(parent, discord.ForumChannel):
            res = await parent.create_thread(name=SCOREBOARD_NAME, embeds=embeds,
                                             auto_archive_duration=10080)
            thread, msg = res.thread, res.message
        else:
            thread = await parent.create_thread(name=SCOREBOARD_NAME,
                                                type=discord.ChannelType.public_thread,
                                                auto_archive_duration=10080)
            msg = await thread.send(embeds=embeds)
        await thread.edit(locked=True)  # só o bot (e moderadores) escrevem aqui
        self.state["scoreboard"] = {"thread_id": thread.id, "message_id": msg.id}
        save_state(self.state)
        return thread


bot = Contador()


# --------------------------------------------------------------------------- comandos

admin = app_commands.Group(
    name="contador", description="Administra o jogo de contagem",
    default_permissions=discord.Permissions(manage_threads=True), guild_only=True,
)


async def need_thread(t: app_commands.AppCommandThread) -> discord.Thread:
    """O tópico pode não estar no cache (ex.: arquivado); busca pela API."""
    thread = await bot.get_thread(t.id)
    if thread is None:
        raise app_commands.AppCommandError(
            f"Não consigo acessar {t.mention}. Confira se o bot pode ver o canal e o histórico.")
    return thread


def to_msg(m: discord.Message) -> game.Msg:
    return game.Msg(m.id, m.author.id, m.author.bot, m.content, m.created_at)


@admin.command(name="adotar", description="Usa um tópico existente como jogo atual (relê o histórico)")
@app_commands.describe(topico="Tópico 'contando <romano>'", numero="Número do jogo, se o nome não tiver romano")
async def adotar(inter: discord.Interaction, topico: app_commands.AppCommandThread, numero: int | None = None):
    number = numero or game.parse_thread_name(topico.name)
    if not number:
        return await inter.response.send_message(
            "Não consegui ler o numeral romano do nome; informe `numero`.", ephemeral=True)
    await inter.response.defer(ephemeral=True, thinking=True)
    topico = await need_thread(topico)
    history = [to_msg(m) async for m in topico.history(limit=None, oldest_first=True)]
    r = game.replay(history)
    async with bot.lock:
        bot.state["game"] = {
            "thread_id": topico.id, "number": number, "count": r.count,
            "last_user_id": r.last_user_id, "last_message_id": r.last_message_id,
            "last_at": r.last_at.isoformat() if r.last_at else None,
        }
        save_state(bot.state)
    await bot.update_scoreboard()
    when = f"<t:{int(r.last_at.timestamp())}:R>" if r.last_at else "—"
    await inter.followup.send(
        f"Jogo **{game.thread_name(number)}** adotado em {topico.mention}.\n"
        f"Contagem atual: **{r.count}** (último: {f'<@{r.last_user_id}>' if r.last_user_id else '—'}, {when}).\n"
        f"Mensagens inválidas no histórico: {len(r.invalid_ids)} (não marquei as antigas).",
        ephemeral=True)


@admin.command(name="importar", description="Contabiliza no placar um jogo que já acabou (relê o tópico)")
@app_commands.describe(topico="Tópico encerrado, ex.: contando I",
                       numero="Número do jogo, se o nome não tiver romano",
                       trancar="Trancar o tópico depois de importar")
async def importar(inter: discord.Interaction, topico: app_commands.AppCommandThread,
                   numero: int | None = None, trancar: bool = True):
    number = numero or game.parse_thread_name(topico.name)
    if not number:
        return await inter.response.send_message(
            "Não consegui ler o numeral romano do nome; informe `numero`.", ephemeral=True)
    if any(h["game"] == number for h in bot.state["history"]):
        return await inter.response.send_message(
            f"**{game.thread_name(number)}** já foi contabilizado.", ephemeral=True)
    if bot.state["game"] and bot.state["game"]["thread_id"] == topico.id:
        return await inter.response.send_message(
            "Esse é o jogo atual; use `/contador encerrar` para fechá-lo.", ephemeral=True)
    await inter.response.defer(ephemeral=True, thinking=True)
    thread = await need_thread(topico)
    history = [to_msg(m) async for m in thread.history(limit=None, oldest_first=True)]
    r = game.replay(history)
    if not r.count:
        return await inter.followup.send("Nenhuma contagem válida nesse tópico.", ephemeral=True)
    async with bot.lock:
        key = str(r.last_user_id)
        bot.state["scores"][key] = bot.state["scores"].get(key, 0) + r.count
        bot.state["history"].append({
            "game": number, "winner_id": r.last_user_id, "points": r.count,
            "ended_at": (r.last_at + INACTIVITY).isoformat(),
        })
        bot.state["history"].sort(key=lambda h: h["game"])
        save_state(bot.state)
    if trancar and not thread.locked:
        try:
            await thread.edit(locked=True, archived=True)
        except discord.HTTPException:
            pass
    await bot.update_scoreboard()
    await inter.followup.send(
        f"**{game.thread_name(number)}** importado: último número **{r.count}** por "
        f"<@{r.last_user_id}> (<t:{int(r.last_at.timestamp())}:f>), +{r.count} pontos.\n"
        f"Mensagens inválidas ignoradas: {len(r.invalid_ids)}. "
        "Se o resultado não bater, ajuste com `/contador pontos`.", ephemeral=True)


async def mark_thread(thread: discord.Thread, number: int) -> tuple[int, int]:
    """Reage aos números especiais que faltam num tópico. Retorna (varridos, adicionadas)."""
    reopen = thread.archived  # tópicos arquivados não aceitam reações
    if reopen:
        await thread.edit(archived=False)
    count, last_user, added, scanned = 0, None, 0, 0
    try:
        async for m in thread.history(limit=None, oldest_first=True):
            if m.author.bot:
                continue
            if game.check(m.content, m.author.id, count, last_user) is not None:
                continue
            count, last_user = count + 1, m.author.id
            scanned += 1
            mine = {str(r.emoji) for r in m.reactions if r.me}
            for emoji in bot.special_reactions(count, number):
                if emoji not in mine:
                    await m.add_reaction(emoji)
                    added += 1
    finally:
        if reopen:
            await thread.edit(archived=True)
    return scanned, added


@admin.command(name="marcar", description="Varre contandos e reage aos números especiais que faltam")
@app_commands.describe(numero="Número do contando (ex.: 1 para o contando I). Padrão: o atual",
                       todos="Varrer todos os contandos, atuais e antigos",
                       topico="Tópico específico (o seletor só mostra tópicos ativos)")
async def marcar(inter: discord.Interaction, numero: int | None = None, todos: bool = False,
                 topico: app_commands.AppCommandThread | None = None):
    await inter.response.defer(ephemeral=True, thinking=True)
    targets: list[tuple[discord.Thread, int]] = []
    if todos or (numero is not None and topico is None):
        found = await bot.contando_threads()
        if todos:
            targets = [(t, n) for n, t in sorted(found.items())]
        elif numero in found:
            targets = [(found[numero], numero)]
        else:
            return await inter.followup.send(
                f"Não achei o tópico **{game.thread_name(numero)}**.", ephemeral=True)
    elif topico is not None:
        number = numero or game.parse_thread_name(topico.name)
        if not number:
            return await inter.followup.send(
                "Não consegui ler o numeral romano do nome; informe `numero`.", ephemeral=True)
        targets = [(await need_thread(topico), number)]
    else:
        g = bot.state["game"]
        if not g:
            return await inter.followup.send("Nenhum jogo ativo; informe `numero`.", ephemeral=True)
        thread = await bot.get_thread(g["thread_id"])
        if thread is None:
            return await inter.followup.send("Não consigo acessar o tópico atual.", ephemeral=True)
        targets = [(thread, g["number"])]

    lines = []
    for thread, number in targets:
        scanned, added = await mark_thread(thread, number)
        lines.append(f"{thread.mention}: {scanned} números varridos, {added} reações adicionadas.")
    await inter.followup.send("\n".join(lines), ephemeral=True)


@admin.command(name="ressincronizar",
               description="Relê o contando atual e corrige a contagem e as reações (ex.: após apagarem um número)")
async def ressincronizar(inter: discord.Interaction):
    if not bot.state["game"]:
        return await inter.response.send_message("Nenhum jogo ativo.", ephemeral=True)
    await inter.response.defer(ephemeral=True, thinking=True)
    async with bot.lock:
        old, new, fixed = await bot.resync()
    await inter.followup.send(
        f"Contagem: **{old}** → **{new}**. Próximo número: **{new + 1}**. "
        f"{fixed} reações corrigidas.", ephemeral=True)


@admin.command(name="recontar", description="Refaz palíndromos/primos/binários de cada um relendo todos os contandos")
async def recontar(inter: discord.Interaction):
    await inter.response.defer(ephemeral=True, thinking=True)
    async with bot.lock:
        n = await bot.recount_stats()
    await bot.update_scoreboard()
    await inter.followup.send(f"Estatísticas refeitas a partir de {n} tópicos.", ephemeral=True)


@admin.command(name="placar", description="Cria (ou recria) o tópico de placar")
@app_commands.describe(canal="Canal onde criar o tópico (padrão: canal do jogo atual)")
async def placar(inter: discord.Interaction,
                 canal: discord.TextChannel | discord.ForumChannel | None = None):
    await inter.response.defer(ephemeral=True, thinking=True)
    parent = canal
    if parent is None and bot.state["game"]:
        t = await bot.get_thread(bot.state["game"]["thread_id"])
        parent = t.parent if t else None
    if parent is None:
        parent = inter.channel.parent if isinstance(inter.channel, discord.Thread) else inter.channel
    thread = await bot.create_scoreboard(parent)
    await inter.followup.send(f"Placar criado em {thread.mention}.", ephemeral=True)


@admin.command(name="pontos", description="Ajusta a pontuação de alguém")
@app_commands.describe(usuario="Quem", quantidade="Pontos", modo="Somar ou definir o total")
@app_commands.choices(modo=[app_commands.Choice(name="somar", value="somar"),
                            app_commands.Choice(name="definir", value="definir")])
async def pontos(inter: discord.Interaction, usuario: discord.User, quantidade: int,
                 modo: app_commands.Choice[str] | None = None):
    key = str(usuario.id)
    async with bot.lock:
        if modo and modo.value == "definir":
            bot.state["scores"][key] = quantidade
        else:
            bot.state["scores"][key] = bot.state["scores"].get(key, 0) + quantidade
        if bot.state["scores"][key] == 0:
            del bot.state["scores"][key]
        save_state(bot.state)
    await bot.update_scoreboard()
    await inter.response.send_message(
        f"{usuario.mention} agora tem **{bot.state['scores'].get(key, 0)}** pontos.", ephemeral=True)


@admin.command(name="status", description="Mostra o estado do jogo atual")
async def status(inter: discord.Interaction):
    g = bot.state["game"]
    if not g:
        pend = bot.state.get("pending_next")
        if pend:
            return await inter.response.send_message(
                f"Nenhum jogo ativo: falta clicar em **Criar {game.thread_name(pend['number'])}** "
                f"em <#{pend['old_thread_id']}>.", ephemeral=True)
        return await inter.response.send_message("Nenhum jogo ativo. Use `/contador adotar`.", ephemeral=True)
    txt = f"Jogo: <#{g['thread_id']}> ({game.thread_name(g['number'])})\nContagem: **{g['count']}**"
    if g.get("last_at"):
        deadline = datetime.fromisoformat(g["last_at"]) + INACTIVITY
        txt += f"\nÚltimo: <@{g['last_user_id']}>\nPerdem <t:{int(deadline.timestamp())}:R> sem contagem."
    await inter.response.send_message(txt, ephemeral=True)


@admin.command(name="encerrar", description="Encerra o jogo agora, dá os pontos e abre o próximo")
async def encerrar(inter: discord.Interaction):
    if not bot.state["game"]:
        return await inter.response.send_message("Nenhum jogo ativo.", ephemeral=True)
    await inter.response.defer(ephemeral=True, thinking=True)
    async with bot.lock:
        txt = await bot.end_game(reason="manual")
    await inter.followup.send(txt, ephemeral=True)


@admin.command(name="trancar", description="Tranca (e arquiva) um tópico")
async def trancar(inter: discord.Interaction, topico: app_commands.AppCommandThread, arquivar: bool = True):
    topico = await need_thread(topico)
    await topico.edit(locked=True, archived=arquivar)
    await inter.response.send_message(f"{topico.mention} trancado.", ephemeral=True)


@admin.command(name="destrancar", description="Destranca um tópico")
async def destrancar(inter: discord.Interaction, topico: app_commands.AppCommandThread):
    topico = await need_thread(topico)
    await topico.edit(locked=False, archived=False)
    await inter.response.send_message(f"{topico.mention} destrancado.", ephemeral=True)


@admin.error
async def on_admin_error(inter: discord.Interaction, error: app_commands.AppCommandError):
    log.exception("erro em comando", exc_info=error)
    msg = f"Erro: `{getattr(error, 'original', error)}`"
    if inter.response.is_done():
        await inter.followup.send(msg, ephemeral=True)
    else:
        await inter.response.send_message(msg, ephemeral=True)


def main() -> None:
    load_env()
    token = os.environ.get("DISCORD_TOKEN")
    if not token or token.startswith("cole"):
        raise SystemExit("Defina DISCORD_TOKEN em .env (token do bot, aba Bot do portal).")
    global INACTIVITY
    INACTIVITY = timedelta(hours=float(os.environ.get("CONTADOR_HORAS", "24")))
    discord.utils.setup_logging(level=logging.INFO)
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
