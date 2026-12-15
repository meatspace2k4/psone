# Crash Bandicoot (SCUS-94900) RAM map

> Generated from `docs/crash_ram.json` by `docs/gen_crash_ram.py`. Edit the JSON, not this file.

RAM dumps from headless runs with scripted pad input, compared across inputs and checked against rendered frames. Measured on N. Sanity Beach unless noted. Raw game units.

Status: **confirmed** fields are the only ones `read_state` uses. **lead**: recorded, not used. **open**: not found. **corrected**: was wrong, kept for history.

## Globals

| Field | Where | Read as | Status | Evidence |
|---|---|---|---|---|
| Player object pointer | `0x800566b4` | ptr | confirmed | 0x8009e3d4 in gameplay (object points back to itself at +0x60 and +0x74); 0x800b07d8 on title and island map; 0 while a level loads |
| Player pointer, other copies | `0x80056d1c` (also `0x80060db0`, `0x80060dec`) | ptr | lead | hold the player pointer during gameplay; not used by read_state |
| Level id | `0x80056710` (also `0x8005c52c`) | i32 | confirmed | 0x19 on title and island map, 0x09 from the 'Loading N. Sanity Beach' screen on, 0x38 in the attract intro |
| Loaded level file | `0x80056738` | string | lead | \S0\S0000009.NSF on the beach, \S1\S0000019.NSF on title/map; not used by read_state |
| Level names (level order) | `0x800f2807` | string | lead | present during loading; no id-to-name mapping yet |
| Paused | `0x80056400` | u32 | confirmed | 1 from the START press at 4705 until the unpause at 4805 (PAUSED menu on screen), 0 in every other sample |
| Title flag | `0x800579b4` | u32 | confirmed | 1 on the title screen and the attract sequence after it, 0 from the island map on |
| Map / scene flag | `0x800579b0` | u32 | confirmed | 1 on the island map and through loading, 0 in gameplay; also 1 in the attract intro (level id 0x38) |
| Crates broken | `0x80061984` | i32 >> 8 | confirmed | spinning the 3 opening crates 0 -> 2 -> 3; one crate gave 1 |
| Deaths this session | `0x800618a0` | i32 >> 8 | confirmed | +1 at each respawn: 1, 2, 3, 4 over four deaths |
| Lives as shown on the HUD | `0x80091a94` | u32 | lead | the plain number the HUD shows; not used by read_state |
| Object lists (handles) | `0x80060db8` | u32 | confirmed | 8 handles of 8 bytes: u32 tag 2, u32 first object. Each list is a tree: next sibling at object +0x68, first child at +0x6c, parent at +0x64. Walking lists 0-7 from field 4600 gives Crash (WillC, list 6, 0x8009e3d4), 4 crates and a crab (list 4), beach scenery (list 3) and the HUD (list 1), every one at its known on-screen position; objects broken or killed leave the lists |
| Free object slots | `0x80060df8` | u32 | lead | a ninth handle (tag 2) whose chain links every unused pool slot through +0x68; their contents are stale data |
| Object pool | `0x80090150` | u32 | lead | 96 slots of 0x25c bytes from 0x80090150 (slot = (obj - 0x80090150) / 0x25c); every listed object except Crash lies on this grid. Crash is a separate block at 0x8009e3d4, right after slot 95 |

## Player object (offset from the pointer at 0x800566b4)

| Field | Where | Read as | Status | Evidence |
|---|---|---|---|---|
| Position x | `+0x80` | i32 | confirmed | Left decreases, Right increases; copy at 0x8009e454 |
| Position y | `+0x84` | i32 | confirmed | rises then falls in a jump; Crash is about 170240 units tall |
| Position z (forward = decreasing) | `+0x88` | i32 | confirmed | Up decreases it steadily; fixed when idle; copies at 0x8009e45c, 0x80061928 |
| Facing (4096 per turn) | `+0x90` | i32 & 0xfff | confirmed | 2048 into the screen, 3072 after moving left, 1024 after moving right |
| Target facing | `+0xb4` | i32 | lead | not used by read_state |
| Velocity x | `+0xa4` | i32 | confirmed | -614400 moving left, +614400 moving right |
| Velocity y | `+0xa8` | i32 | confirmed | -136000 idle on the ground |
| Velocity z | `+0xac` | i32 | confirmed | -614400 moving forward |
| On ground | `+0xc8` | u32 & 0x40000 | confirmed | set standing/walking (0x60801, 0x60901), clear in every jump/fall sample; agrees with |y - floor| < 64 in 455 of 477 gameplay samples (rest: slope edges, crate-bounce field) |
| Entry / respawn sequence | `+0x120` | u32 & 0x8000 | confirmed | 0x8001 during the level-start wash-up (4160-4570) and after each death until Crash can move (4980-5150, 5610-5680) |
| Wumpa fruit | `+0x160` | i32 >> 8 | confirmed | bouncing on the wumpa crate: 0 -> 1 -> ... -> 6 (fields 4715-4975); HUD shows the same count a few fields later |
| Lives | `+0x164` | i32 >> 8 | confirmed | 4 at start; one lost per death at respawn, matching the HUD; 1-up raised it 4 -> 5 at field 4915 |
| Ground height under Crash | `+0x184` | i32 | confirmed | equals y within ~10 units standing on sand (1387520); reads the crate top (1484288) above a crate; garbage during respawn. +0x188 was a misreport. Over the first pit (from field ~4920 in the deaths scenario, Crash at z 31323392 and falling) it reads 0x80000001 = -2147483647, the engine's 'nothing below' value, until the death |
| Death cause (GOOL state while dying) | `+0x120` | u32 | confirmed | the same word as 'entering'. While dying it holds 0x4029 for the pit fall (4950-4980) and 0x22 for each crab death (5390-5610, 5920-6150 in the deaths scenario; 0x22 again at 6450 in a longer run). Normal play shows 0x1 idle, 0x5 walk, 0x9 jump, 0x90 spin |
| Last object Crash touched | `+0x7c` | u32 | confirmed | pointer to an object in the table: the crab Crash jumped on (4900), the crab that killed him (5400-5600, 5920-5940, name CrabC). 0 during the pit death. read_state reports the killer's kind from it when the death cause is enemy |
| Dying | `+0x1b0` | u16 | confirmed | 0xffff normally; 0x6400 from death until respawn starts (pit 4950-4980, crab 5390-5610, 5920-6150, 6450-6680); never changes in non-death runs |
| +0x13c (not a death flag) | `+0x13c` | u32 | corrected | 255 normally, 0x900/0x1300/0x300 during deaths, but also 0x2400 for one crate-bounce sample; superseded by +0x1b0 |

## Any GOOL object (offset from an object in the object table)

| Field | Where | Read as | Status | Evidence |
|---|---|---|---|---|
| Parent (list head or object) | `+0x64` | u32 | lead | list objects point at their handle (0x80060dc0.. ), children at their parent object |
| Next sibling | `+0x68` | u32 | confirmed | chains the objects of a list; 0 ends it |
| First child | `+0x6c` | u32 | confirmed | Crash's children are his shadow (ShadC) and DoctC; the crab's child is its shadow |
| GOOL code entry pointer | `+0x20` | u32 | confirmed | points at a loaded GOOL entry (magic 0x0100ffff, type 11) whose name says what the object is |
| Object position x | `+0x80` | i32 | confirmed | same layout as Crash's (+0x80/84/88). Crates sit still at their spawn points; the crab patrols in x (1880244 -> 2204044 over 4700-4840) |
| Object position y | `+0x84` | i32 | confirmed | see x |
| Object position z | `+0x88` | i32 | confirmed | see x |
| Spawn record pointer | `+0x110` | u32 | confirmed | points into the zone entity list; 0 for HUD objects, shadows and effects |

## GOOL code entry (offset from the pointer at object +0x20)

| Field | Where | Read as | Status | Evidence |
|---|---|---|---|---|
| GOOL entry name (EID) | `+0x4` | u32 | confirmed | Crash's 5-character EID, 6 bits per character from bit 25 down ('0-9a-zA-Z_!'): WillC = Crash, BoxsC = crate, CrabC = crab, BeaOC / JunOC = beach / jungle scenery, ShadC = shadow, DispC = HUD, DoctC = child of Crash |
| GOOL type id | `+0x10` | u32 | confirmed | first word of the entry's first item (pointer at entry +0x10): 0 WillC, 4 DispC, 5 DoctC, 27 BeaOC, 29 ShadC, 31 CrabC, 34 BoxsC |
| Enemy kind (by GOOL entry name) | `+0x4` | u32 | confirmed | CrabC objects patrol and kill Crash on contact (crab death at 5390 in the deaths scenario). The first crab (entity 14) is in the list at 4840 and gone at 4880 after Crash lands on it (it is knocked off screen), while crates spawned earlier stay listed, so removal means defeated, not out of range. Turtle and plant not reached yet |

## Spawn record (offset from the pointer at object +0x110)

| Field | Where | Read as | Status | Evidence |
|---|---|---|---|---|
| Entity id | `+0x8` | u16 | confirmed | unique per placed entity and stable across despawn/respawn (crates 6, 7, 10, 13; first crab 14; reappear with the same ids after a death) |
| Entity subtype | `+0x13` | u8 | confirmed | byte after the entity type (0x22 crate, 0x1f crab, 0x1b beach scenery); copied to object +0xd4. For crates it is the crate kind, see crate_kind |
| Crate kind (entity subtype of a BoxsC) | `+0x13` | u8 | confirmed | subtype 6: the crate Crash bounced on gave 1 wumpa per bounce (wumpa scenario); 10: the "?" crate, which dropped a 1-up when spun (oneup scenario); 9: the crate with the Aku Aku face left of the path at (1790720, 1076736, 30975488) |

## Not located

| Field | Where | Read as | Status | Evidence |
|---|---|---|---|---|
| Level progress / checkpoint | - | - | open | no global tracks path position or checkpoint id; counters that grow over a run (0x80056d10, 0x80056ccc) are allocation counters. Raw z is the only progress signal |
| Crate broken | - | - | lead | a broken crate's object leaves the lists the same field crates_broken rises (oneup: entities 7 and 10 gone at 4745 with crates_broken 2, entity 6 at 4760 with 3). read_state lists only intact spawned crates. A per-entity broken flag for crates that are out of range was not found |

## Getting to gameplay

START at field 3400 (release 3410), Cross on the island map at 3800 (release 3810); beach loads ~3850; Crash moves from ~4500. Field numbers depend on emulator boot timing.
