# Updated CPU Rules For Console Sim And FPGA Draft

## Goal

The original CPU policy produced too many `BLOCK` actions because many turns ended in score ties and the tie-break rule always selected `BLOCK`.

This updated rule set keeps the CPU deterministic and FPGA-friendly, but now makes the CPU more competitive by:

- increasing attack pressure when the player is ahead or playing passively
- reserving healing for genuinely low-HP situations
- reducing non-attack streaks by penalizing repeated passive CPU actions
- using past player and CPU actions to choose more logical counters

## Unchanged Gameplay Rules

- Actions remain `A`, `B`, `H`, `I`.
- HP update rules and clamp range remain `0..9`.
- The turn result table is unchanged.
- The deterministic startup policy is unchanged:
  - Turn 1: `B`
  - Turn 2: `A`
  - Turn 3: if `player_hp_prev2 < player_hp_prev1` then `A`, else `B`
- The forced-block override is unchanged:
  - If the CPU used the same non-`B` action for 3 turns in a row and lost HP in each of those 3 turns, force the next 2 CPU actions to `B`.

## New Hard Repetition Constraint

The current simulator adds a hard repetition penalty for both player and CPU.

- `ATTACK` is allowed up to 3 consecutive turns.
  - The 4th consecutive `ATTACK` applies an extra `-1 HP` penalty.
- `HEAL` is allowed up to 2 consecutive turns.
  - The 3rd consecutive `HEAL` applies an extra `-1 HP` penalty.
- `BLOCK` is allowed up to 3 consecutive turns.
  - The 4th consecutive `BLOCK` applies an extra `-1 HP` penalty.
- `IDLE` has no repetition penalty.

Implementation order:

1. Resolve the normal action-vs-action gain/loss from the turn table.
2. Check whether the chosen action exceeds its allowed streak.
3. If yes, subtract an additional `1 HP` from that side for that turn.

This rule is symmetric. It applies to both the human player and the CPU.

## Updated Scoring Inputs

Use the same history registers and add a few derived flags:

- `P1, P2, P3`: most recent player actions
- `C1, C2, C3`: most recent CPU actions
- `player_hp`, `cpu_hp`: HP values after the previous turn

Derived flags:

- `p_attack2 = (P1==A && P2==A)`
- `p_attack3 = (P1==A && P2==A && P3==A)`
- `p_heal2 = (P1==H && P2==H)`
- `p_block2 = (P1==B && P2==B)`
- `p_alt_ABA = (P3==A && P2==B && P1==A)`
- `p_alt_AHA = (P3==A && P2==H && P1==A)`
- `p_idle_last = (P1==I)`
- `p_heal_last = (P1==H)`
- `p_block_last = (P1==B)`
- `cpu_low = (cpu_hp <= 2)`
- `cpu_midlow = (cpu_hp <= 4)`
- `plr_low = (player_hp <= 2)`
- `player_pressing = (player_hp >= cpu_hp)`
- `cpu_trailing = (player_hp > cpu_hp)`
- `cpu_ahead = (cpu_hp > player_hp)`
- `c_wasA = (C1==A)`
- `c_wasB = (C1==B)`
- `c_wasH = (C1==H)`
- `c_wasI = (C1==I)`
- `p_attack_last = (P1==A)`
- `player_passive2 = (P1 in {H,I,B} && P2 in {H,I,B})`
- `c_repeat_non_attack = (C1 in {B,H,I})`
- `c_non_attack2 = (C1 in {B,H,I} && C2 in {B,H,I})`

## Updated Scores

For turns 4 and later:

```text
S_A = 4*[cpu_trailing] + 3*[p_heal2] + 2*[p_heal_last] + 2*[p_idle_last]
    + 2*[player_passive2] + 2*[c_repeat_non_attack] + 1*[p_block_last]
    + 1*[p_alt_AHA] + 1*[p_alt_ABA] + 1*[plr_low]
    - 3*[c_wasA] - 2*[cpu_low]

S_B = 5*[p_attack3] + 3*[p_attack2] + 2*[p_alt_ABA]
    + 2*[player_pressing AND (P1==A OR P2==A)]
    + 1*[c_wasH AND p_attack_last]
    - 3*[c_wasB] - 1*[p_heal2]

S_H = 6*[cpu_low] + 3*[cpu_midlow] + 1*[p_block2]
    - 3*[c_wasH] - 3*[player_pressing] - 2*[p_attack2] - 1*[cpu_trailing]

S_I = 2*[p_block2] + 1*[p_heal_last AND cpu_ahead] + 1*[p_idle_last]
    - 3*[player_pressing] - 2*[c_wasI] - 1*[c_non_attack2]
```

## Why These Changes Help

- `ATTACK` now becomes the default pressure move when the CPU is behind, when the player is passive, or when the CPU has spent too many recent turns not attacking.
- `BLOCK` remains the main answer to repeated player attacks.
- `HEAL` is now limited to situations where the CPU is actually low enough to justify recovery.
- `IDLE` is kept as a niche action for stable, low-pressure board states instead of a common fallback.

## Updated Tie-Break Policy

If one action has the highest score, choose it.

If there is a tie for the highest score, use this deterministic priority:

1. If `cpu_low` and `H` is tied for max, choose `H`.
2. Else if `p_attack2` and `B` is tied for max, choose `B`.
3. Else if the player is passive (`p_heal2` or `p_heal_last` or `player_passive2`) and `A` is tied for max, choose `A`.
4. Else if `p_block2` and `A` is tied for max, choose `A`.
5. Else if `p_block2` and `I` is tied for max and the player is not pressing, choose `I`.
6. Else remove the most recently used tied CPU actions if alternatives exist.
7. If a tie still remains, rotate by fixed order `A -> B -> H -> I` using round index.

This keeps the CPU deterministic for Verilog implementation, but avoids the old "any tie means block" trap.

## Practical Effect Expected

- `ATTACK` should appear much more often, especially when the CPU is behind or the player gives up tempo by healing, idling, or blocking.
- `BLOCK` should still appear as the strongest response to repeated player attack patterns.
- `HEAL` should still happen, but mostly when CPU HP is low enough to justify the risk.
- `IDLE` should remain rare and should mainly appear in low-pressure stall states.
- Long streaks of repeated `ATTACK`, `HEAL`, or `BLOCK` should now self-punish, which discourages degenerate loops for both sides.

## Implementation Notes For FPGA

- All new terms are simple boolean flags plus small signed integer sums.
- The tie-break policy can be implemented as a priority chain after score comparison.
- The round-based rotation fallback can use `round_counter[1:0]`.
- The repetition constraint only needs a short same-action streak detector per side.
- In the current simulator log, each turn also records `repeat_penalty player/cpu` so the penalty trigger can be inspected after a run.
- No randomness is required.
