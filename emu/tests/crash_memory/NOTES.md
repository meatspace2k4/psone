# Crash Bandicoot (USA, SCUS-94900) RAM map

All measurements are from this emulator on N. Sanity Beach (level id 9). The method was RAM dumps
(`PSX_DUMPRAM`) from headless runs with scripted or closed-loop pad input (`PSX_INPUT`, `PSX_CONTROL`),
diffed across inputs and checked against rendered frames of the same input. A RAM address `A` is at file offset
`A - 0x80000000`. "x256" means the value is stored shifted left by 8, so read it as `value >> 8`.
`validate.py` re-checks every field below (27 checks, all pass on the current build).

## How to call

```python
from crash_memory import read_state
state = read_state(open('ram_4600.bin', 'rb').read())   # 2 MB main RAM image
```
Example, Crash idle at the spawn point:
```json
{"level_id": 9, "level": "N. Sanity Beach", "mode": "gameplay", "lives": 4, "wumpa": 0, "crates_broken": 0, "deaths": 0,
 "crash": {"x": 2073344, "y": 1387511, "z": 34188544, "yaw": 2048, "facing_deg": 180.0, "vx": 0, "vy": -136000, "vz": 0,
           "on_ground": true, "height_above_floor": -9, "life": "alive", "alive": true}}
```
For `loading`, `title`, `map` and `cutscene` only `level_id`, `level` (if known) and `mode` are returned.

## Globals

| Address | Read as | Meaning | Evidence |
|---|---|---|---|
| `0x800566b4` | u32 pointer | Player GOOL object (Crash) | `0x8009e3d4` throughout gameplay, including after deaths and respawns. The object points to itself at +0x60 and +0x74. It is `0x800b07d8` (a different object) on title and map, and 0 during the black transition and the loading card. Copies at `0x80056d1c`, `0x80060db0`, `0x80060dec` |
| `0x80056710` | i32 | Level id (NSF number) | `0x19` on title and map, `0x09` from map selection on, `0x38` in the attract intro cutscene. Matches the formatted file name at `0x80056738` (`\S0\S0000009.NSF`, `\S1\S0000019.NSF`). Copy at `0x8005c52c` |
| `0x80056400` | u32 | Paused | 1 from START at 4705 to START at 4805, with "PAUSED" on screen. 0 in every other sample |
| `0x800579b4` | u32 | Title flag | 1 on the title screen and attract sequence, 0 once the map is up |
| `0x800579b0` | u32 | Map / non-gameplay scene | 1 on the island map and through loading, 0 in gameplay, 1 in the intro cutscene |
| `0x80061984` | u32 x256 | Crates broken in this level | One crate spun: 0→1. All three opening crates spun: 0→2→3 |
| `0x800618a0` | u32 x256 | Deaths | Goes up by 1 when each respawn starts (1, 2, 3, 4 over four deaths) |

Game mode, in this order: pointer 0 → `loading`; title flag → `title`; map flag → `map`, or `cutscene` if the
level id is `0x38`; otherwise `gameplay`, or `paused` if the pause flag is 1.

## Player object (base = `*0x800566b4`)

| Offset | Read as | Meaning | Evidence |
|---|---|---|---|
| +0x80/+0x84/+0x88 | i32 x, y, z | World position | Left/Right move x the opposite ways (x 2073344 → 1872640 holding Left). y rises and falls in a jump (+180k at the apex). Up decreases z (34188544 → 33643776). Frozen when idle |
| +0x90 | i32, 4096 = 360° | Facing (yaw) | 2048 facing into the screen, 3073 after walking left, 1025 after walking right |
| +0xa4/+0xa8/+0xac | i32 | Velocity x, y, z | vx = ∓614400 walking left/right, vz = -614400 walking forward, vy > 0 when rising, -136000 on the ground, -3072000 in a pit fall. Roughly world units per second: walking covered ~9200 units per field at |v| = 614400 |
| +0xc8 bit 0x40000 | flag | On ground | Set standing or walking, clear in all jump and fall samples. Agrees with \|y - floor\| < 64 in 455 of 477 samples; the rest are slope edges and the one field of a crate bounce |
| +0x120 bit 0x8000 | flag | Entry / respawn sequence | `0x8001` during the level-start wash-up (4160–4570) and after each death until Crash moves again. Other values seen: 0x1 idle, 0x5 walk, 0x9 jump, 0x90 spin, 0x4029 pit death, 0x22 enemy death |
| +0x160 | i32 x256 | Wumpa fruit | 0→1→…→6 bouncing on the wumpa crate at the start; the HUD shows the same counts a few fields later |
| +0x164 | i32 x256 | Lives | 4 at the start. Down 1 at each respawn (4→3→2→1→0, HUD "1" then "0"). 4→5 when the 1-up from the ? crate is collected (HUD 4→5) |
| +0x184 | i32 | Floor height under Crash | 1387520 on the sand (y 1387511 standing), 1484288 over the crate top. Meaningless during death and respawn (reported as null). +0x188 is not a height |
| +0x1b0 | u16 | Death marker | 0xffff normally. 0x6400 from each death (pit 4950, crab 5390, 5920, 6450) until the respawn starts. Unchanged in all non-death runs |

`crash.life` is `dying` if +0x1b0 != 0xffff, else `entering` if +0x120 has 0x8000 set, else `alive`.

Rejected leads: +0x13c (255 normally, 0x300/0x900/0x1300 during deaths) also reads 0x2400 during a crate bounce, so it
is not a death flag. 0x80061978 = 4 never changes (it is not lives). 0x80091a94 is the HUD's displayed lives,
which lags the real value.

## Not found / not validated

- Level progress or checkpoint id: not found. Counters that grow over a run (0x80056d10, 0x80056ccc) are
  allocation counters and keep rising across deaths. Raw z is the only progress signal. On N. Sanity Beach it
  runs toward -z, and a respawn resets it to the spawn value 34188544 (no checkpoint was reached).
- Level names other than N. Sanity Beach: the name strings sit in loaded data (`0x800f2807` during loading,
  in level order), but no id-to-name mapping was confirmed. Only ids 9, 0x19 and 0x38 were observed.
- Other levels: the player pointer and globals are fixed addresses, but none of this was checked outside
  N. Sanity Beach, title, map, loading and the intro cutscene.
- Game over, boss levels, bonus rounds, the save/password screens: not observed.

## Reproducing (current build)

`validate.py` holds the five input scripts: modes+pause, movement, deaths, wumpa and 1-up. Boot sequence:
START at 3400, CROSS on the map at 3800, loading card from ~3850, Crash in control from ~4570.
