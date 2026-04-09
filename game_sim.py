from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from dataclasses import dataclass, field
from enum import Enum

if os.name == "nt":
    import msvcrt
else:
    import select
    import termios
    import tty


class Action(str, Enum):
    ATTACK = "A"
    BLOCK = "B"
    HEAL = "H"
    IDLE = "I"


ACTION_KEYS = {
    "a": Action.ATTACK,
    "d": Action.BLOCK,
    "w": Action.HEAL,
    "s": Action.IDLE,
}

ACTION_LABELS = {
    Action.ATTACK: "ATTACK",
    Action.BLOCK: "BLOCK",
    Action.HEAL: "HEAL",
    Action.IDLE: "IDLE",
}

TIE_FALLBACK_ORDER = [Action.ATTACK, Action.BLOCK, Action.HEAL, Action.IDLE]
REPEAT_LIMITS = {
    Action.ATTACK: 3,
    Action.HEAL: 2,
    Action.BLOCK: 3,
}

GAIN_TABLE: dict[tuple[Action, Action], tuple[int, int]] = {
    (Action.ATTACK, Action.ATTACK): (-1, -1),
    (Action.BLOCK, Action.BLOCK): (0, 0),
    (Action.HEAL, Action.HEAL): (2, 2),
    (Action.IDLE, Action.IDLE): (0, 0),
    (Action.ATTACK, Action.BLOCK): (0, 0),
    (Action.BLOCK, Action.ATTACK): (0, 0),
    (Action.ATTACK, Action.HEAL): (0, -1),
    (Action.HEAL, Action.ATTACK): (-1, 0),
    (Action.ATTACK, Action.IDLE): (0, -2),
    (Action.IDLE, Action.ATTACK): (-2, 0),
    (Action.BLOCK, Action.HEAL): (0, 2),
    (Action.HEAL, Action.BLOCK): (2, 0),
    (Action.BLOCK, Action.IDLE): (0, 0),
    (Action.IDLE, Action.BLOCK): (0, 0),
    (Action.HEAL, Action.IDLE): (2, 0),
    (Action.IDLE, Action.HEAL): (0, 2),
}


def clamp_hp(value: int) -> int:
    return max(0, min(9, value))


@dataclass
class GameState:
    player_hp: int = 9
    cpu_hp: int = 9
    player_action_reg: Action = Action.IDLE
    cpu_action_reg: Action = Action.IDLE
    round_counter: int = 0
    cpu_turn_index: int = 0
    forced_block_counter: int = 0
    paused: bool = True
    game_over: bool = False
    winner: str | None = None
    last_user_gain: int = 0
    last_cpu_gain: int = 0
    last_cpu_delta: int = 0
    last_player_repeat_penalty: int = 0
    last_cpu_repeat_penalty: int = 0
    display_mode: str = "GO"
    status_line: str = "Press q to start"
    player_hist: list[Action] = field(
        default_factory=lambda: [Action.IDLE, Action.IDLE, Action.IDLE]
    )
    cpu_hist: list[Action] = field(
        default_factory=lambda: [Action.IDLE, Action.IDLE, Action.IDLE]
    )
    cpu_hp_delta_hist: list[int] = field(default_factory=lambda: [0, 0, 0])
    player_hp_prev1: int = 9
    player_hp_prev2: int = 9
    log_path: Path = field(
        default_factory=lambda: Path(__file__).with_name("game_sim_runtime.log")
    )
    session_index: int = 0

    def reset(self) -> None:
        log_path = self.log_path
        session_index = self.session_index
        self.__dict__.update(GameState(log_path=log_path).__dict__)
        self.session_index = session_index

    def start_new_session(self, label: str) -> None:
        self.session_index += 1
        header = (
            f"\n=== Session {self.session_index}: {label} "
            f"at {time.strftime('%Y-%m-%d %H:%M:%S')} ==="
        )
        self.append_log_line(header)

    def toggle_run_pause(self) -> None:
        if self.game_over:
            self.reset()
            self.paused = False
            self.display_mode = "RUN"
            self.status_line = "Restarted. Choose an action."
            self.start_new_session("restart")
            return

        self.paused = not self.paused
        if self.paused:
            self.display_mode = "GO"
            self.status_line = "Paused. Press q to resume."
            self.append_log_line("STATE pause")
        else:
            self.display_mode = "RUN"
            self.status_line = "Running. Choose an action."
            self.start_new_session("start" if self.round_counter == 0 else "resume")

    def apply_turn(self, player_action: Action) -> None:
        player_hp_before = self.player_hp
        cpu_hp_before = self.cpu_hp
        forced_before = self.forced_block_counter
        self.player_action_reg = player_action
        self.cpu_action_reg, cpu_reason, cpu_scores = self.choose_cpu_action()
        self.display_mode = "ACTION_VIEW"
        self.render()
        time.sleep(0.9)

        self.last_user_gain, self.last_cpu_gain = GAIN_TABLE[
            (self.player_action_reg, self.cpu_action_reg)
        ]
        self.last_player_repeat_penalty = self.compute_repeat_penalty(
            self.player_action_reg, self.player_hist
        )
        self.last_cpu_repeat_penalty = self.compute_repeat_penalty(
            self.cpu_action_reg, self.cpu_hist
        )
        self.last_user_gain += self.last_player_repeat_penalty
        self.last_cpu_gain += self.last_cpu_repeat_penalty
        self.display_mode = "RESULT_VIEW"
        penalty_notes = []
        if self.last_player_repeat_penalty:
            penalty_notes.append("player repeat penalty -1")
        if self.last_cpu_repeat_penalty:
            penalty_notes.append("cpu repeat penalty -1")
        self.status_line = (
            f"Turn result: player {format_signed(self.last_user_gain)}, "
            f"cpu {format_signed(self.last_cpu_gain)}"
        )
        if penalty_notes:
            self.status_line += " | " + ", ".join(penalty_notes)
        self.render()
        time.sleep(0.9)

        old_cpu_hp = self.cpu_hp
        self.player_hp = clamp_hp(self.player_hp + self.last_user_gain)
        self.cpu_hp = clamp_hp(self.cpu_hp + self.last_cpu_gain)
        self.last_cpu_delta = self.cpu_hp - old_cpu_hp

        self.round_counter += 1
        self.cpu_turn_index += 1
        self.update_histories()
        self.check_forced_block_override()
        self.log_turn(
            player_hp_before=player_hp_before,
            cpu_hp_before=cpu_hp_before,
            cpu_reason=cpu_reason,
            cpu_scores=cpu_scores,
            forced_before=forced_before,
        )
        self.check_win()

        if not self.game_over:
            self.display_mode = "RUN"
            self.status_line = "Choose next action."

    def compute_repeat_penalty(self, action: Action, history: list[Action]) -> int:
        limit = REPEAT_LIMITS.get(action)
        if limit is None:
            return 0

        streak = 1
        for past_action in history:
            if past_action != action:
                break
            streak += 1

        return -1 if streak > limit else 0

    def choose_cpu_action(self) -> tuple[Action, str, dict[str, int] | None]:
        if self.forced_block_counter > 0:
            self.forced_block_counter -= 1
            return Action.BLOCK, "forced block override", None

        turn_number = self.cpu_turn_index + 1
        if turn_number == 1:
            return Action.BLOCK, "startup rule turn 1", None
        if turn_number == 2:
            return Action.ATTACK, "startup rule turn 2", None
        if turn_number == 3:
            action = (
                Action.ATTACK
                if self.player_hp_prev2 < self.player_hp_prev1
                else Action.BLOCK
            )
            return action, "startup rule turn 3 hp compare", None

        p1, p2, p3 = self.player_hist
        c1, _, _ = self.cpu_hist
        p_attack2 = p1 == Action.ATTACK and p2 == Action.ATTACK
        p_attack3 = p_attack2 and p3 == Action.ATTACK
        p_heal2 = p1 == Action.HEAL and p2 == Action.HEAL
        p_block2 = p1 == Action.BLOCK and p2 == Action.BLOCK
        p_alt_aba = p3 == Action.ATTACK and p2 == Action.BLOCK and p1 == Action.ATTACK
        p_alt_aha = p3 == Action.ATTACK and p2 == Action.HEAL and p1 == Action.ATTACK
        cpu_low = self.cpu_hp <= 2
        cpu_midlow = self.cpu_hp <= 4
        plr_low = self.player_hp <= 2
        player_pressing = self.player_hp >= self.cpu_hp
        cpu_trailing = self.player_hp > self.cpu_hp
        cpu_ahead = self.cpu_hp > self.player_hp
        p_idle_last = p1 == Action.IDLE
        p_heal_last = p1 == Action.HEAL
        p_block_last = p1 == Action.BLOCK
        p_attack_last = p1 == Action.ATTACK
        player_passive2 = p2 in {Action.HEAL, Action.IDLE, Action.BLOCK} and p1 in {
            Action.HEAL,
            Action.IDLE,
            Action.BLOCK,
        }
        c_was_a = c1 == Action.ATTACK
        c_was_b = c1 == Action.BLOCK
        c_was_h = c1 == Action.HEAL
        c_was_i = c1 == Action.IDLE
        c_repeat_non_attack = c1 in {Action.BLOCK, Action.HEAL, Action.IDLE}
        c_non_attack2 = self.cpu_hist[0] in {
            Action.BLOCK,
            Action.HEAL,
            Action.IDLE,
        } and self.cpu_hist[1] in {Action.BLOCK, Action.HEAL, Action.IDLE}

        scores = {
            Action.ATTACK: 4 * cpu_trailing
            + 3 * p_heal2
            + 2 * p_heal_last
            + 2 * p_idle_last
            + 2 * player_passive2
            + 2 * c_repeat_non_attack
            + 1 * p_block_last
            + 1 * p_alt_aha
            + 1 * p_alt_aba
            + 1 * plr_low
            - 3 * c_was_a
            - 2 * cpu_low,
            Action.BLOCK: 5 * p_attack3
            + 3 * p_attack2
            + 2 * p_alt_aba
            + 2 * (player_pressing and (p_attack_last or p2 == Action.ATTACK))
            + 1 * (c_was_h and p_attack_last)
            - 3 * c_was_b
            - 1 * p_heal2,
            Action.HEAL: 6 * cpu_low
            + 3 * cpu_midlow
            + 1 * p_block2
            - 3 * c_was_h
            - 3 * player_pressing
            - 2 * p_attack2
            - 1 * cpu_trailing,
            Action.IDLE: 2 * p_block2
            + 1 * (p_heal_last and cpu_ahead)
            + 1 * p_idle_last
            - 3 * player_pressing
            - 2 * c_was_i
            - 1 * c_non_attack2,
        }

        max_score = max(scores.values())
        winners = [action for action, score in scores.items() if score == max_score]
        if len(winners) > 1:
            action, reason = self.break_score_tie(
                winners,
                cpu_low,
                p_attack2,
                p_block2,
                p_heal2,
                p_heal_last,
                player_passive2,
                player_pressing,
            )
            return action, reason, {action.value: score for action, score in scores.items()}
        return (
            winners[0],
            "score max",
            {action.value: score for action, score in scores.items()},
        )

    def break_score_tie(
        self,
        winners: list[Action],
        cpu_low: bool,
        p_attack2: bool,
        p_block2: bool,
        p_heal2: bool,
        p_heal_last: bool,
        player_passive2: bool,
        player_pressing: bool,
    ) -> tuple[Action, str]:
        if cpu_low and Action.HEAL in winners:
            return Action.HEAL, "score tie -> heal on low cpu hp"
        if p_attack2 and Action.BLOCK in winners:
            return Action.BLOCK, "score tie -> block vs repeated attack"
        if (p_heal2 or p_heal_last or player_passive2) and Action.ATTACK in winners:
            return Action.ATTACK, "score tie -> attack vs passive player"
        if p_heal2 and Action.ATTACK in winners:
            return Action.ATTACK, "score tie -> attack vs repeated heal"
        if p_block2 and Action.ATTACK in winners:
            return Action.ATTACK, "score tie -> attack to break block stall"
        if p_block2 and Action.IDLE in winners and not player_pressing:
            return Action.IDLE, "score tie -> idle vs repeated block"

        for action in self.cpu_hist:
            if action in winners and len(winners) > 1:
                reduced = [candidate for candidate in winners if candidate != action]
                if reduced:
                    winners = reduced

        ordered = sorted(
            winners,
            key=lambda action: (
                TIE_FALLBACK_ORDER.index(action) - (self.round_counter % len(TIE_FALLBACK_ORDER))
            )
            % len(TIE_FALLBACK_ORDER),
        )
        return ordered[0], "score tie -> rotate least-recent action"

    def update_histories(self) -> None:
        self.player_hist = [self.player_action_reg] + self.player_hist[:2]
        self.cpu_hist = [self.cpu_action_reg] + self.cpu_hist[:2]
        self.cpu_hp_delta_hist = [self.last_cpu_delta] + self.cpu_hp_delta_hist[:2]
        self.player_hp_prev2 = self.player_hp_prev1
        self.player_hp_prev1 = self.player_hp

    def check_forced_block_override(self) -> None:
        c1, c2, c3 = self.cpu_hist
        d1, d2, d3 = self.cpu_hp_delta_hist
        repeated = c1 == c2 == c3 and c1 in {Action.ATTACK, Action.HEAL, Action.IDLE}
        losing = d1 < 0 and d2 < 0 and d3 < 0
        if repeated and losing and self.forced_block_counter == 0:
            self.forced_block_counter = 2
            self.append_log_line(
                "CPU override armed: forced_block_counter set to 2 after repeated losing non-block actions"
            )

    def log_turn(
        self,
        player_hp_before: int,
        cpu_hp_before: int,
        cpu_reason: str,
        cpu_scores: dict[str, int] | None,
        forced_before: int,
    ) -> None:
        score_text = ""
        if cpu_scores:
            score_text = (
                " | scores "
                + ", ".join(f"{name}:{score}" for name, score in cpu_scores.items())
            )
        self.append_log_line(
            f"R{self.round_counter}: player={self.player_action_reg.value} "
            f"cpu={self.cpu_action_reg.value} | "
            f"player_hp {player_hp_before}->{self.player_hp} | "
            f"cpu_hp {cpu_hp_before}->{self.cpu_hp} | "
            f"gain {format_signed(self.last_user_gain)}/{format_signed(self.last_cpu_gain)} | "
            f"repeat_penalty {format_signed(self.last_player_repeat_penalty)}/"
            f"{format_signed(self.last_cpu_repeat_penalty)} | "
            f"cpu_reason={cpu_reason} | "
            f"forced_block {forced_before}->{self.forced_block_counter}"
            f"{score_text}"
        )

    def append_log_line(self, line: str) -> None:
        with self.log_path.open("a", encoding="utf-8") as log_file:
            log_file.write(f"{line}\n")

    def check_win(self) -> None:
        if self.player_hp == 0 and self.cpu_hp == 0:
            self.game_over = True
            self.paused = True
            self.winner = "draw"
            self.display_mode = "GAME_OVER"
            self.status_line = "Double KO. Press q to restart."
        elif self.cpu_hp == 0:
            self.game_over = True
            self.paused = True
            self.winner = "player"
            self.display_mode = "GAME_OVER"
            self.status_line = "Player wins. Press q to restart."
        elif self.player_hp == 0:
            self.game_over = True
            self.paused = True
            self.winner = "cpu"
            self.display_mode = "GAME_OVER"
            self.status_line = "CPU wins. Press q to restart."

    def render(self) -> None:
        clear_screen()
        print("Logic Warriors Console Simulation")
        print("--------------------------------")
        print("Controls: q=start/pause/restart | w=heal | a=attack | s=idle | d=block | x=exit")
        print()

        if self.display_mode == "GO":
            self.print_displays("G", "O", " ", " ")
        elif self.display_mode == "ACTION_VIEW":
            self.print_displays(
                str(self.player_hp),
                self.player_action_reg.value,
                self.cpu_action_reg.value,
                str(self.cpu_hp),
            )
        elif self.display_mode == "RESULT_VIEW":
            self.print_displays(
                result_token(self.last_user_gain),
                abs_token(self.last_user_gain),
                result_token(self.last_cpu_gain),
                abs_token(self.last_cpu_gain),
            )
        elif self.display_mode == "GAME_OVER":
            if self.winner == "player":
                self.print_displays("W", "I", "N", " ")
            elif self.winner == "cpu":
                self.print_displays("L", "O", "S", "E")
            else:
                self.print_displays("D", "R", "A", "W")
        else:
            self.print_displays(
                str(self.player_hp),
                self.player_action_reg.value,
                self.cpu_action_reg.value,
                str(self.cpu_hp),
            )

        print()
        print(f"Round: {self.round_counter}")
        print(f"Player HP: {self.player_hp} | CPU HP: {self.cpu_hp}")
        print(f"Last player action: {ACTION_LABELS[self.player_action_reg]}")
        print(f"Last CPU action: {ACTION_LABELS[self.cpu_action_reg]}")
        print(f"Forced block counter: {self.forced_block_counter}")
        print(f"Player history P1,P2,P3: {[a.value for a in self.player_hist]}")
        print(f"CPU history C1,C2,C3: {[a.value for a in self.cpu_hist]}")
        print(f"CPU HP delta D1,D2,D3: {self.cpu_hp_delta_hist}")
        print(f"Log file: {self.log_path.name}")
        print()
        print(self.status_line)

    @staticmethod
    def print_displays(d3: str, d2: str, d1: str, d0: str) -> None:
        print(f"display-3  display-2  display-1  display-0")
        print(f"   {d3:^3}        {d2:^3}        {d1:^3}        {d0:^3}")


def clear_screen() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def format_signed(value: int) -> str:
    return f"{value:+d}"


def result_token(value: int) -> str:
    return "-" if value < 0 else " "


def abs_token(value: int) -> str:
    return str(abs(value))


class RawKeyReader:
    def __enter__(self) -> "RawKeyReader":
        self.fd = None
        self.old_settings = None
        if os.name != "nt":
            self.fd = sys.stdin.fileno()
            self.old_settings = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if os.name != "nt" and self.fd is not None and self.old_settings is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.old_settings)

    def poll_key(self) -> str | None:
        if os.name == "nt":
            if not msvcrt.kbhit():
                return None
            key = msvcrt.getwch()
            if key in ("\x00", "\xe0"):
                msvcrt.getwch()
                return None
            return key.lower()

        ready, _, _ = select.select([sys.stdin], [], [], 0.05)
        if ready:
            return sys.stdin.read(1).lower()
        return None


def main() -> None:
    state = GameState()
    with RawKeyReader() as key_reader:
        needs_render = True
        while True:
            if needs_render:
                state.render()
                needs_render = False
            time.sleep(0.05)
            key = key_reader.poll_key()
            if key is None:
                continue
            if key == "q":
                state.toggle_run_pause()
                needs_render = True
                continue
            if key == "\x03":
                raise KeyboardInterrupt
            if key == "x":
                break
            if state.paused or state.game_over:
                continue
            action = ACTION_KEYS.get(key)
            if action is None:
                state.status_line = "Invalid key. Use w/a/s/d or q."
                needs_render = True
                continue
            state.apply_turn(action)
            needs_render = True


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nExiting simulation.")
