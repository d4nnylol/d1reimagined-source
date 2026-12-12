// SPDX-FileCopyrightText: Copyright 2026 Destiny 1 Preservation Project
// SPDX-License-Identifier: GPL-2.0-or-later

//! D1: the Reef's ambient life, served by the host itself while players are in the Vestian
//! Outpost (`social_landing`, activity 39).
//!
//! The Reef's cast bundle (`0xE525F723`) has a startup script that keeps the outpost alive after
//! its people are placed. Public instances have no mission-script bridge yet (stream A2), so
//! nothing ran it: the people stood at their posts and nothing else happened. The placement is in
//! the joining list (`generated::place_social_cast`); this module does what the script does over
//! time, as udt 5 deltas (`ActivityInstance::ambient_rows_due`):
//!
//! * **The patrols.** The two Awoken patrols (squads 25 and 36) walk their posts in order from a
//!   random one: the squad's objective is `patrolling_awoken_obj` (kind 3, sub 5) and its task the
//!   post; the next post is set [`PATROL_EVERY`] later.
//! * **The flybys.** Every 2 to 10 s one of the seven Awoken ship flybys (cinematics, subs 38-44)
//!   that is not flying starts.
//! * **The servitor.** One of the three servitor balls (objects, subs 2-4) is created.
//! * **The idles.** Each bound person's idle performance ([`IDLES`], machines, subs 46-61) starts
//!   with a new generation, and starts again every [`IDLE_EVERY`]: the client plays a performance
//!   once per generation (updater `0x21E730` wants one newer than it processed), so one sent once
//!   left Variks standing after his first walk.
//!
//! **Not served:** the stop performance the script pauses each patrol on at its post
//! (`0xC9D5FDBF`, subs 65 and 66; the walkers come from their squads, not bound members), and the
//! lines it cues into Petra's and her guards' performances.
//!
//! **One outpost per instance.** The state lives in one [`ReefState`] per shared instance (keyed by
//! its host id, so every player in that Reef sees the same posts, servitor and flybys); each
//! connection ([`SocialAmbient`]) sends the rows that changed since it last sent them. A player
//! who joins later gets the current posts and servitor at once, and the flybys from the next one
//! on (a flyby mid-flight is not restarted).
//!
//! ⚠ **STAND-INS** (no capture or content gives them):
//! * [`PATROL_EVERY`]: the script waits for the walker to reach the post (`count_at_firing_area`),
//!   which the client does not report to this host, then stops for 9 s; here the next post is set
//!   a walk's stand-in time plus that stop after the last.
//! * [`FLYBY_REST`]: a flyby is stopped (so it can play again) this long after it started, well
//!   after its flight; the script's own end is the client's cinematic-finished report, which this
//!   host does not read here. A flyby is never stopped or restarted mid-flight: a run that did
//!   (12 December, 10:23) crashed in the client's physics cast (`TtAabbCastQuery::processLeaf`,
//!   eboot `0xC5A2A9`) on a removed object.
//! * [`IDLE_EVERY`]: no capture or content gives when the script starts an idle again, or how long
//!   each one runs.
//! * A patrol squad's value is the placed squad's (`generated::reef_squad_image`) with only its
//!   objective and task changed, the same generation, so the walker is not created again.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, OnceLock, Weak};
use std::time::{Duration, Instant};

use serde_json::json;

use d1_oracle::sensor::SensorClientRef;

use crate::row_encoders::{EncodeContext, Encoded, MappedRef, RowEncoders, TAG_SQUAD};
use crate::rows::{Row, RowKey};

/// The Reef's cast group (bundle `0xE525F723`).
pub const REEF_GROUP: u32 = 0xE525_F723;

const KIND_SQUAD: u8 = 1;
const KIND_OBJECTIVE: u8 = 3;
const KIND_OBJECT: u8 = 4;
const KIND_CINEMATIC: u8 = 6;
const KIND_MACHINE: u8 = crate::row_encoders::KIND_MACHINE;

/// The bound people's idle performances (machine sub, cue): the cue each performance record's
/// person plays. Not Xûr's (58).
pub const IDLES: &[(i16, u32)] = &[
    (46, 0x970C_71A4),
    (47, 0xAB40_C90B),
    (48, 0x4012_7D73),
    (49, 0xE51D_73FD),
    (50, 0x4012_7D73),
    (51, 0xAA18_865F), // Variks
    (52, 0x780A_6C55),
    (53, 0xE51D_73FD),
    (54, 0x780A_6C55),
    (55, 0xE51D_73FD),
    (56, 0x780A_6C55),
    (57, 0x1448_DB86),
    (59, 0x780A_6C55),
    (60, 0x780A_6C55),
    (61, 0x3D4F_466F),
];

/// ⚠ STAND-IN: an idle starts again this long after its last start, at random within the range,
/// so the people do not move in step.
pub const IDLE_EVERY: (Duration, Duration) = (Duration::from_secs(25), Duration::from_secs(45));

/// `patrolling_awoken_obj`.
const PATROL_OBJECTIVE: i16 = 5;
/// ⚠ STAND-IN: how long after a post is set the next one is (a 20 s walk, the script's 9 s stop
/// and its 1 s wait; see the module doc).
pub const PATROL_EVERY: Duration = Duration::from_secs(30);

/// `(squad sub, [(task index, task influencer)])`: the script's post lists (sc_patrol_main,
/// sc_patrol_dock) resolved against the objective's task table (identifiers from the 56578 content:
/// task name hash → index, the index's influencer).
const PATROLS: [(i16, &[(i64, i64)]); 2] = [
    // 0xEC07E528, 0xC0E4C096, 0xD7D39C68, 0xAFF0971E, 0x249E368E, 0x27A44B86, 0xBDC6A75E
    (25, &[(0, 2), (1, 3), (2, 4), (3, 5), (4, 6), (5, 7), (6, 8)]),
    // 0x313F6118, 0x304E6A04, 0xD7BDB0DC, 0x7159C2ED, 0x9A362235, 0xDDAC709A, 0x59FE5754,
    // 0x328328C4, 0xD6EF4BB8
    (36, &[(13, 16), (14, 17), (15, 18), (7, 10), (8, 11), (10, 13), (11, 14), (12, 15), (9, 12)]),
];

/// The flyby cinematics' subs (reef_ship_flyby_awoken01-07).
const FLYBYS: [i16; 7] = [38, 39, 40, 41, 42, 43, 44];
/// ⚠ STAND-IN: how long after its start a flyby is stopped and may be picked again.
pub const FLYBY_REST: Duration = Duration::from_secs(60);

/// The servitor balls' subs (servitor_ball_a-c).
const SERVITORS: [i16; 3] = [2, 3, 4];

#[derive(Debug)]
struct Patrol {
    squad: i16,
    posts: &'static [(i64, i64)],
    post: usize,
    /// When the next post is set.
    at: Instant,
}

/// One Reef instance's outpost: what every player in it is shown. Each row's version moves on
/// when its value changes.
#[derive(Debug)]
pub struct ReefState {
    rng: u64,
    servitor: i16,
    patrols: Vec<Patrol>,
    flyby_at: Instant,
    /// When each flyby that is flying started.
    flybys: [Option<Instant>; 7],
    /// Each idle's generation and when it starts again, in [`IDLES`] order.
    idles: Vec<(u32, Instant)>,
    versions: HashMap<RowKey, u64>,
    clock: u64,
}

impl ReefState {
    fn new(seed: u64, now: Instant) -> Self {
        let mut s = Self {
            rng: seed | 1,
            servitor: SERVITORS[0],
            patrols: Vec::new(),
            flyby_at: now,
            flybys: [None; 7],
            idles: Vec::new(),
            versions: HashMap::new(),
            clock: 0,
        };
        s.servitor = SERVITORS[s.random(3) as usize];
        s.bump(key(KIND_OBJECT, s.servitor));
        for (squad, posts) in PATROLS {
            let post = s.random(posts.len() as u64) as usize;
            s.patrols.push(Patrol { squad, posts, post, at: now + PATROL_EVERY });
            s.bump(key(KIND_SQUAD, squad));
        }
        for &(sub, _) in IDLES {
            let at = now + s.idle_wait();
            s.idles.push((1, at));
            s.bump(key(KIND_MACHINE, sub));
        }
        s
    }

    fn idle_wait(&mut self) -> Duration {
        let (low, high) = IDLE_EVERY;
        low + Duration::from_millis(self.random((high - low).as_millis() as u64 + 1))
    }

    fn random(&mut self, below: u64) -> u64 {
        // xorshift64*
        self.rng ^= self.rng >> 12;
        self.rng ^= self.rng << 25;
        self.rng ^= self.rng >> 27;
        self.rng.wrapping_mul(0x2545_F491_4F6C_DD1D) % below.max(1)
    }

    fn bump(&mut self, k: RowKey) {
        self.clock += 1;
        self.versions.insert(k, self.clock);
    }

    /// Run the outpost's clock up to `now`.
    fn advance(&mut self, now: Instant) {
        // The patrols.
        for i in 0..self.patrols.len() {
            while now >= self.patrols[i].at {
                let p = &mut self.patrols[i];
                p.post = (p.post + 1) % p.posts.len();
                p.at += PATROL_EVERY;
                let k = key(KIND_SQUAD, p.squad);
                self.bump(k);
            }
        }
        // The idles: each starts again with the next generation.
        for i in 0..IDLES.len() {
            while now >= self.idles[i].1 {
                let wait = self.idle_wait();
                let idle = &mut self.idles[i];
                idle.0 += 1;
                idle.1 += wait;
                self.bump(key(KIND_MACHINE, IDLES[i].0));
            }
        }
        // The flybys: each is stopped FLYBY_REST after its start (its flight long over), and every
        // 2 to 10 s one that is not flying starts.
        for i in 0..FLYBYS.len() {
            if self.flybys[i].is_some_and(|at| now >= at + FLYBY_REST) {
                self.flybys[i] = None;
                self.bump(key(KIND_CINEMATIC, FLYBYS[i]));
            }
        }
        if now >= self.flyby_at {
            self.flyby_at = now + Duration::from_millis(2000 + self.random(8001));
            let free: Vec<usize> = (0..FLYBYS.len()).filter(|i| self.flybys[*i].is_none()).collect();
            if !free.is_empty() {
                let pick = free[self.random(free.len() as u64) as usize];
                self.flybys[pick] = Some(now);
                self.bump(key(KIND_CINEMATIC, FLYBYS[pick]));
            }
        }
    }
}

/// The outposts by shared-instance host id (weak: an outpost ends with its last connection).
fn outposts() -> &'static Mutex<HashMap<u64, Weak<Mutex<ReefState>>>> {
    static OUTPOSTS: OnceLock<Mutex<HashMap<u64, Weak<Mutex<ReefState>>>>> = OnceLock::new();
    OUTPOSTS.get_or_init(Default::default)
}

/// The outpost of instance `host`, made at `now` when no connection holds one.
fn outpost(host: u64, now: Instant) -> Arc<Mutex<ReefState>> {
    let mut all = outposts().lock().unwrap_or_else(|e| e.into_inner());
    all.retain(|_, w| w.strong_count() > 0);
    if let Some(s) = all.get(&host).and_then(Weak::upgrade) {
        return s;
    }
    let s = Arc::new(Mutex::new(ReefState::new(seed(), now)));
    all.insert(host, Arc::downgrade(&s));
    s
}

/// One connection's view of its Reef instance's outpost.
pub struct SocialAmbient {
    state: Option<Arc<Mutex<ReefState>>>,
    /// The client took the full list (its first udt 6 after one): until then the host's full-list
    /// repeats go on (a list sent before the world is built is dropped) and nothing is due here.
    taken: bool,
    /// Each row's version as this connection last sent it.
    sent: HashMap<RowKey, u64>,
    encoders: RowEncoders,
}

impl std::fmt::Debug for SocialAmbient {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SocialAmbient").field("taken", &self.taken).field("sent", &self.sent.len()).finish()
    }
}

impl SocialAmbient {
    /// The driver for `world`, when it is a social space with an ambient script here (the Reef).
    pub fn for_world(world: &str, _now: Instant) -> Option<Self> {
        (world == "social_landing").then(|| Self {
            state: None,
            taken: false,
            sent: HashMap::new(),
            encoders: RowEncoders::new(),
        })
    }

    /// The client reported (udt 6) after a full list went out: it holds the world's list.
    pub fn list_taken(&mut self) {
        self.taken = true;
    }

    /// Whether the client holds the world's list (see [`Self::list_taken`]).
    pub fn taken(&self) -> bool {
        self.taken
    }

    /// A full list just went out, which put every row back to the list's value: the servitor and
    /// the patrols' posts are due again. The flybys are not (a ship restarted mid-flight); they go
    /// out at their next change.
    pub fn mark_resend(&mut self) {
        self.sent.retain(|k, _| k.kind == KIND_CINEMATIC);
    }

    /// The rows due at `now` for the connection of shared instance `host` (`stamp_tick`: the udt 5
    /// stamp the frame goes out with), as entries for one delta. Empty when nothing is due.
    pub fn due(&mut self, host: u64, now: Instant, stamp_tick: u32) -> Vec<SensorClientRef> {
        if !self.taken {
            return Vec::new();
        }
        let joined = self.state.is_none();
        let state = self.state.get_or_insert_with(|| outpost(host, now)).clone();
        let mut s = state.lock().unwrap_or_else(|e| e.into_inner());
        if joined {
            // A late joiner: no flyby that started before it joined is restarted mid-flight.
            for (k, v) in s.versions.iter() {
                if k.kind == KIND_CINEMATIC {
                    self.sent.insert(*k, *v);
                }
            }
        }
        s.advance(now);
        let mut due: Vec<(RowKey, u64)> = s.versions.iter().filter(|(k, v)| self.sent.get(k) != Some(v)).map(|(k, v)| (*k, *v)).collect();
        due.sort_by_key(|(_, v)| *v);
        let ctx = EncodeContext { stamp_tick, machine: 0 };
        let mut out = Vec::new();
        for (k, v) in due {
            self.sent.insert(k, v);
            let row = match k.kind {
                KIND_OBJECT => self.encode(k, "object", json!({"present": true}), None, (true, true), ctx),
                KIND_SQUAD => {
                    let Some(p) = s.patrols.iter().find(|p| p.squad == k.index) else { continue };
                    let (task, influencer) = p.posts[p.post];
                    // The placed squad's one person and generation (wave 1 → generation 2).
                    let state = json!({
                        "objective": {"bundle": REEF_GROUP, "typeId": KIND_OBJECTIVE, "typeIndex": PATROL_OBJECTIVE},
                        "task": task,
                        "taskInfluencer": influencer,
                        "roster": [1],
                        "wave": 1,
                    });
                    self.encode(k, "squad", state, Some((TAG_SQUAD, crate::generated::reef_squad_image())), (true, true), ctx)
                }
                KIND_MACHINE => {
                    let Some(i) = IDLES.iter().position(|(sub, _)| *sub == k.index) else { continue };
                    let state = json!({"performance": {"name": IDLES[i].1, "generation": s.idles[i].0}});
                    self.encode(k, "machine", state, None, (true, false), ctx)
                }
                KIND_CINEMATIC => {
                    let Some(i) = FLYBYS.iter().position(|f| *f == k.index) else { continue };
                    let state = if s.flybys[i].is_some() { json!({"playing": {"id": 1, "startedAt": stamp_tick}}) } else { json!({"playing": null}) };
                    self.encode(k, "cinematic", state, None, (true, false), ctx)
                }
                _ => None,
            };
            out.extend(row);
        }
        out
    }

    fn encode(
        &mut self,
        key: RowKey,
        kind: &str,
        state: serde_json::Value,
        a: Option<(u32, Vec<u8>)>,
        (has_a, has_b): (bool, bool),
        ctx: EncodeContext,
    ) -> Option<SensorClientRef> {
        let base = Row { has_a, has_b, a, b: None };
        let map = |v: &serde_json::Value| {
            Some(MappedRef {
                group: v.get("bundle")?.as_u64()? as u32,
                kind: v.get("typeId")?.as_u64()? as u8,
                index: v.get("typeIndex")?.as_i64()? as i16,
            })
        };
        match self.encoders.encode(key, kind, &state, Some(&base), ctx, &map) {
            Encoded::Row(row) => Some(row.to_client(key)),
            other => {
                tracing::warn!("Reef ambient: {kind} {key} not encoded: {other:?}");
                None
            }
        }
    }
}

fn key(kind: u8, index: i16) -> RowKey {
    RowKey { group: REEF_GROUP, kind, index }
}

fn seed() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0x9E37_79B9_7F4A_7C15, |d| d.as_nanos() as u64)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn of(rows: &[SensorClientRef], kind: u8) -> Vec<&SensorClientRef> {
        rows.iter().filter(|c| c.name_i8 == kind).collect()
    }

    #[test]
    fn the_reef_comes_alive_over_time() {
        const HOST: u64 = 0xD1A0_0000_0000_7701;
        let t0 = Instant::now();
        let mut a = SocialAmbient::for_world("social_landing", t0).unwrap();
        // Nothing before the client holds the list.
        assert!(a.due(HOST, t0, 5).is_empty());
        a.list_taken();
        let first = a.due(HOST, t0, 10);
        // A servitor ball, both patrol squads on a post of their objective, and a flyby.
        assert_eq!(of(&first, KIND_OBJECT).len(), 1);
        let squads = of(&first, KIND_SQUAD);
        assert_eq!(squads.len(), 2);
        let placed = crate::generated::reef_squad_image();
        for s in &squads {
            let (tag, img) = s.a_value.as_ref().unwrap();
            assert_eq!(*tag, TAG_SQUAD);
            assert_eq!(img.len(), placed.len());
            assert_eq!(img[0..4], REEF_GROUP.to_le_bytes());
            assert_eq!((img[4], i16::from_le_bytes([img[6], img[7]])), (KIND_OBJECTIVE, PATROL_OBJECTIVE));
            // The placed squad's one person and generation, so the walker is not created again.
            assert_eq!(img[0x2C..0x32], placed[0x2C..0x32]);
            assert_eq!(img[0x44..0x48], placed[0x44..0x48]);
            assert_eq!(img[0x44..0x48], 2u32.to_le_bytes());
        }
        assert_eq!(of(&first, KIND_CINEMATIC).len(), 1);
        // Every idle starts on its cue at generation 1: Variks's (51) on his own.
        let idles = of(&first, KIND_MACHINE);
        assert_eq!(idles.len(), IDLES.len());
        let generation = |c: &SensorClientRef| {
            let (tag, img) = c.a_value.as_ref().unwrap();
            assert_eq!((*tag, img.len()), (crate::row_encoders::TAG_MACHINE, 48));
            assert_eq!(img[4..8], crate::row_encoders::NONE_HASH.to_le_bytes());
            u32::from_le_bytes(img[8..12].try_into().unwrap())
        };
        assert!(idles.iter().all(|c| generation(c) == 1 && !c.has_b));
        let variks = idles.iter().find(|c| c.name_sub == 51).unwrap();
        assert_eq!(variks.a_value.as_ref().unwrap().1[0..4], 0xAA18_865Fu32.to_le_bytes());
        // Nothing changed, nothing sent.
        assert!(a.due(HOST, t0 + Duration::from_millis(100), 11).is_empty());
        // The patrols move on to their next post.
        let next = a.due(HOST, t0 + PATROL_EVERY, 300);
        let moved = of(&next, KIND_SQUAD);
        assert_eq!(moved.len(), 2);
        let task = |c: &SensorClientRef| c.a_value.as_ref().unwrap().1[0x6C..0x70].to_vec();
        for m in &moved {
            let before = squads.iter().find(|s| s.name_sub == m.name_sub).unwrap();
            assert_ne!(task(m), task(before));
        }
        // A full list puts the rows back: the servitor and both patrols' posts go out again.
        a.mark_resend();
        let again = a.due(HOST, t0 + PATROL_EVERY + Duration::from_millis(100), 301);
        assert_eq!(of(&again, KIND_OBJECT).len(), 1);
        assert_eq!(of(&again, KIND_SQUAD).len(), 2);
        // A flyby is stopped only FLYBY_REST after it started.
        let late = a.due(HOST, t0 + FLYBY_REST, 600);
        assert!(!of(&late, KIND_CINEMATIC).is_empty());
        // Within any IDLE_EVERY every idle starts again, on a newer generation.
        let restarted = a.due(HOST, t0 + FLYBY_REST + IDLE_EVERY.1, 1500);
        let again = of(&restarted, KIND_MACHINE);
        assert_eq!(again.len(), IDLES.len());
        assert!(again.iter().all(|c| generation(c) >= 2));
        // Only the Reef has one.
        assert!(SocialAmbient::for_world("city_tower", t0).is_none());
    }

    #[test]
    fn players_in_one_reef_see_the_same_outpost() {
        const HOST: u64 = 0xD1A0_0000_0000_7702;
        let t0 = Instant::now();
        let mut a = SocialAmbient::for_world("social_landing", t0).unwrap();
        a.list_taken();
        let first = a.due(HOST, t0, 10);
        let posts = |rows: &[SensorClientRef]| -> Vec<(i16, Vec<u8>)> {
            let mut v: Vec<_> = of(rows, KIND_SQUAD).iter().map(|c| (c.name_sub, c.a_value.as_ref().unwrap().1.clone())).collect();
            v.sort();
            v
        };
        // A second player joins 10 s later: the same servitor, the patrols where they are, and no
        // flyby mid-flight.
        let late = t0 + Duration::from_secs(10);
        a.due(HOST, late, 100);
        let mut b = SocialAmbient::for_world("social_landing", late).unwrap();
        b.list_taken();
        let joined = b.due(HOST, late, 20);
        assert_eq!(of(&joined, KIND_OBJECT)[0].name_sub, of(&first, KIND_OBJECT)[0].name_sub);
        assert!(of(&joined, KIND_CINEMATIC).is_empty());
        assert_eq!(posts(&joined), posts(&first));
        // From then on both get the same changes: the patrols' next post.
        let next = t0 + PATROL_EVERY;
        let na = a.due(HOST, next, 300);
        let nb = b.due(HOST, next, 210);
        assert_eq!(posts(&na).len(), 2);
        assert_eq!(posts(&na), posts(&nb));
        // Another instance is another outpost.
        let mut c = SocialAmbient::for_world("social_landing", t0).unwrap();
        c.list_taken();
        assert!(!c.due(HOST + 1, next, 5).is_empty());
    }
}
