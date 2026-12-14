//! `LARP_HEAP_DIRECT=1` (opt-in, default off; LarpCity #5707, after Nipeno's
//! `RicerBoy/DropItLikeItsHot#289` design): the fed heap's card buffer in
//! card memory the CPU maps (GPU_UPLOAD, `Shadow::fed_copy`), and an
//! announcement written into it in place where that is as safe as the
//! queued copy it replaces.
//!
//! The queued copy (`Feed::queue`) puts the bytes up on the copy queue just
//! ahead of the next submission, and every submission waits for the copy
//! queue (`Host::behind_copies`): much of the graphics queue's idle a frame
//! is that wait. Written in place, the bytes need no copy and no wait.
//!
//! The cut. A queued copy goes with the first host submission that takes
//! the feed's copies after it was queued (`heapfeed::send`, inside
//! `Host::submit`, under the submission lock). Since submit-ahead the
//! title's `ExecuteCommandLists` usually returns before that: its calls wait
//! in submit-ahead's line or on a queue held at a wait for a memory value,
//! and `Host::submit` runs later on the submit thread. So the moment that
//! decides which submission sees a queued copy is the host submission's cut,
//! not the title's call. Writes in place are numbered by the same moment:
//! [`cut_locked`] is called in every `Host::submit` right after its last
//! take of the feed's copies, under the feed's lock, and it waits for the
//! bytes of every write in place decided before it. A write in place decided
//! before submission `n`'s cut is seen by `n` whole, exactly as a copy queued
//! then would be.
//!
//! Per [`SPAN`]-byte stripe of the heap, two marks, each a host submission
//! number:
//! - `COPY`: the submission whose cut took the newest queued copy into the
//!   stripe, or [`PENDING`] while that copy waits for a cut. Its copy has run
//!   once that submission has finished (`crate::host::finished`). Until then
//!   a write in place could be overwritten by that older copy, so the stripe
//!   is queued.
//! - `DIRECT`: the first submission that can see the stripe's newest write
//!   in place: the one after the newest cut when the write was decided. While
//!   that submission is cut and not finished, a write in place could change
//!   bytes it reads, so the stripe is queued instead, as today: its copy goes
//!   with the next cut.
//!
//! Title submissions waiting in submit-ahead's line (or held at a memory
//! wait) are not counted as in flight, on purpose: none of them is cut yet,
//! so a write in place before their cut reaches each of them whole, and the
//! queued copy that would replace it would be taken by the very same cut and
//! reach the same submission.
//!
//! Needs GPU upload heaps: Windows 11 24H2 or later with a large BAR (on
//! older releases the runtime has none, and the heap is fed through the copy
//! queue whatever the switch says).
//!
//! Local adaptation: announcements travel the single-lock feed path while in
//! use (never the shard path), so every queue, mark and cut meets under the
//! feed's lock exactly as above. The write-combining drain after bytes land
//! uses an `SFENCE` on x86-64 (cheaper than a full `SeqCst` fence); other
//! architectures keep the `SeqCst` fence.

use std::sync::OnceLock;
use std::sync::atomic::{AtomicU64, Ordering::Acquire, Ordering::Relaxed, Ordering::Release, Ordering::SeqCst};

/// Bytes of a stripe: the heap's title range is cut into stripes of this
/// size from address 0. 1 KiB cuts false-sharing CopyPending cascades on
/// small ~128-byte ranges in dense scenes (~2.8 MiB of packed marks for a
/// 174 MiB heap, fitting `copy` and `direct` in one cache line). The order of
/// the writes themselves is kept by coarser pieces ([`ORDER_SPAN`]).
const SPAN: usize = 1 << 10;

/// `LARP_HEAP_DIRECT=1` (opt-in, default off): whether the fed heap is requested
/// in CPU-mapped card memory (`D3D12_HEAP_TYPE_GPU_UPLOAD`). Hosts without GPU
/// upload heaps fall back to the copy queue regardless. Read once.
pub(crate) fn wanted() -> bool {
    static ON: OnceLock<bool> = OnceLock::new();
    *ON.get_or_init(|| {
        std::env::var("LARP_HEAP_DIRECT").is_ok_and(|v| {
            let v = v.trim();
            v == "1" || v.eq_ignore_ascii_case("on") || v.eq_ignore_ascii_case("true")
        })
    })
}

/// Whether the fed heap may be made in CPU-mapped card memory: requires
/// D3D12 GPU upload heap support (`D3D12_FEATURE_D3D12_OPTIONS16::GPUUploadHeapSupported`).
pub(crate) fn mapped_heap_allowed(upload_heaps: bool) -> bool {
    upload_heaps
}

/// A stripe's `COPY` mark while its newest queued copy waits for a cut.
const PENDING: u64 = u64::MAX;

/// Whether a write in place is safe for a stripe whose marks are `copy` and
/// `direct`, with submissions up to `cut` cut and up to `finished` done.
pub(crate) fn may_write(copy: u64, direct: u64, finished: u64, cut: u64) -> bool {
    let copy_landed = copy <= finished;
    let seen_in_flight = direct > finished && direct <= cut;
    copy_landed && !seen_in_flight
}

/// Why a range may not be written in place ([`Marks::check`]).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Verdict {
    InPlace,
    /// A queued copy into a stripe has not run (or not been cut).
    CopyPending,
    /// A submission in flight is the first to see a stripe's newest write in place.
    InFlight,
}

/// The two marks of a single stripe, packed into 16 bytes so `Marks::check`
/// touches one cache line instead of two disjoint arrays.
#[repr(C)]
struct StripeMark {
    copy: AtomicU64,
    direct: AtomicU64,
}

/// The two marks of every stripe of the heap.
struct Marks {
    stripes: Box<[StripeMark]>,
}

fn stripes_of(from: usize, to: usize) -> std::ops::RangeInclusive<usize> {
    from / SPAN..=(to - 1) / SPAN
}

impl Marks {
    /// For a heap of `heap_len` bytes whose first fill is queued: every
    /// stripe waits for its cut.
    fn new(heap_len: usize) -> Marks {
        let stripes = heap_len.div_ceil(SPAN);
        Marks {
            stripes: (0..stripes)
                .map(|_| StripeMark { copy: AtomicU64::new(PENDING), direct: AtomicU64::new(0) })
                .collect(),
        }
    }

    /// Heap offsets `[from, to)` (`from < to`) against submissions cut up to
    /// `cut` and finished up to `finished`.
    fn check(&self, from: usize, to: usize, finished: u64, cut: u64) -> Verdict {
        let mut verdict = Verdict::InPlace;
        for s in stripes_of(from, to) {
            // Queued copies take priority. Avoid touching the direct mark
            // for pending stripes, or after a direct conflict when only a
            // pending copy can still change the verdict.
            let Some(m) = self.stripes.get(s) else { return Verdict::CopyPending };
            let c = m.copy.load(Relaxed);
            if c > finished {
                return Verdict::CopyPending;
            }
            if verdict == Verdict::InPlace && !may_write(c, m.direct.load(Relaxed), finished, cut) {
                verdict = Verdict::InFlight;
            }
        }
        verdict
    }

    /// `[from, to)` written in place with submissions up to `cut` cut: the
    /// next one is the first to see it.
    fn wrote(&self, from: usize, to: usize, cut: u64) {
        for s in stripes_of(from, to) {
            if let Some(m) = self.stripes.get(s) {
                // Feed::put is the only writer. The feed lock
                // serializes it with cut_locked, and CUT never decreases.
                // Repeated writes in a cut need no locked read-modify-write.
                debug_assert!(m.direct.load(Relaxed) <= cut + 1);
                m.direct.store(cut + 1, Relaxed);
            }
        }
    }

    /// `[from, to)` queued for a copy: pending until a cut takes it.
    fn queued(&self, from: usize, to: usize) {
        for s in stripes_of(from, to) {
            if let Some(m) = self.stripes.get(s) {
                m.copy.store(PENDING, Relaxed);
            }
        }
    }

    /// Submission `number`'s cut took the queued copies into `[at, at + len)`
    /// of `ranges`: every copy queued so far (a take empties the feed's list, all
    /// under its lock), so each stripe's newest copy is among them.
    fn sent(&self, ranges: impl Iterator<Item = (u64, u64)>, number: u64) {
        for (at, len) in ranges.filter(|&(_, len)| len > 0) {
            for s in stripes_of(at as usize, (at + len) as usize) {
                if let Some(m) = self.stripes.get(s) {
                    m.copy.store(number, Relaxed);
                }
            }
        }
    }
}

static MARKS: OnceLock<Marks> = OnceLock::new();

/// The newest host submission past its cut ([`cut_locked`]). Set under the
/// feed's lock.
static CUT: AtomicU64 = AtomicU64::new(0);

/// The newest host submission whose lists were handed to the card
/// ([`executed`], fired from `Host::submit` right after `send_groups` /
/// `send_lists`, on every path past the cut via a guard). P0 (#5707): a
/// write in place decided while `CUT > EXECUTED` would be stamped
/// `CUT + 1` ("first seen by N+1") yet land in card memory ahead of
/// submission N's GPU reads, tearing across them; while the window is open
/// every write falls back to its queued copy instead.
static EXECUTED: AtomicU64 = AtomicU64::new(0);

/// Number of independent write-order buckets ([`OrderMask`]'s width).
const WRITE_BUCKETS: usize = 64;

/// Bytes of heap one write-order bucket stands for before the buckets wrap:
/// a mark's [`SPAN`]. Measured on the heavy scene (`LARP_HEAP_DIRECT_STATS=1`,
/// 2026-12-14): writes in place crowd together, so coarser pieces (64 KiB,
/// 256 buckets) made six times as many of them wait for one another and cost
/// a quarter of the frame rate; 1024 buckets at this size cut the waits by a
/// quarter with no change in frame rate that one run each could show. Left
/// as it was.
const ORDER_SPAN: usize = SPAN;

/// The write-order buckets a batch of writes in place touches.
#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
pub(super) struct OrderMask([u64; WRITE_BUCKETS / 64]);

impl OrderMask {
    const ALL: OrderMask = OrderMask([u64::MAX; WRITE_BUCKETS / 64]);

    /// Adds the buckets of heap-relative bytes `[from, to)`.
    #[inline]
    pub(super) fn add(&mut self, from: usize, to: usize) {
        if from >= to {
            return;
        }
        let first = from / ORDER_SPAN;
        let last = (to - 1) / ORDER_SPAN;
        if last - first >= WRITE_BUCKETS - 1 {
            *self = Self::ALL;
            return;
        }
        for piece in first..=last {
            let bucket = piece & (WRITE_BUCKETS - 1);
            self.0[bucket / 64] |= 1u64 << (bucket % 64);
        }
    }

    /// The buckets, lowest first.
    fn buckets(self) -> impl Iterator<Item = usize> {
        self.0.into_iter().enumerate().flat_map(|(word, mut bits)| {
            std::iter::from_fn(move || {
                (bits != 0).then(|| {
                    let bit = bits.trailing_zeros() as usize;
                    bits &= bits - 1;
                    word * 64 + bit
                })
            })
        })
    }
}

/// One cache-line-aligned ticket bucket for serializing overlapping card-buffer
/// writes without blocking inside the feed lock (`FEED -> WRITE_ORDER` convoy).
///
/// Tickets are reserved non-blockingly while `FEED` is held, establishing a
/// strict global total order across all touched buckets (Wait-for graph is a
/// DAG, so multi-bucket reservations cannot deadlock). Ranges in different
/// buckets copy to GPU_UPLOAD memory in parallel; overlapping ranges share at
/// least one [`ORDER_SPAN`] piece and therefore wait on the common bucket's
/// `done` counter until the earlier writer has drained its WC stores
/// (`SFENCE`).
#[repr(align(64))]
struct WriteBucket {
    next: AtomicU64,
    done: AtomicU64,
}

impl WriteBucket {
    const fn new() -> Self {
        Self { next: AtomicU64::new(0), done: AtomicU64::new(0) }
    }
}

static WRITE_ORDER_BUCKETS: [WriteBucket; WRITE_BUCKETS] = [const { WriteBucket::new() }; WRITE_BUCKETS];

/// Waiters past their spins and yields, asleep until woken ([`sleep_until`]).
static SLEEPERS: AtomicU64 = AtomicU64::new(0);
/// What the sleepers sleep on. A leaf lock: nothing is taken while it is
/// held, and what a sleeper waits for is read from atomics alone.
static WAKE: (std::sync::Mutex<()>, std::sync::Condvar) = (std::sync::Mutex::new(()), std::sync::Condvar::new());

/// Sleeps until `ready`, woken by [`wake_sleepers`] after whatever makes it
/// so was stored. In place of sleeping a millisecond at a time: the wait
/// ends when the write it waits for does, and a writer that waits for its
/// turn no longer keeps the writers behind it, and the cut behind them,
/// waiting for the rest of its millisecond. The millisecond stays as the
/// longest one wait goes without looking again.
///
/// No wake is lost: the sleeper counts itself before it looks (`SeqCst`),
/// the waker stores before it reads the count (`SeqCst`), so one of the two
/// sees the other; a waker that sees a sleeper takes the lock the sleeper
/// looks under, so it notifies after the sleeper has either seen the store
/// or begun to wait.
#[cold]
fn sleep_until(ready: impl Fn() -> bool) {
    SLEEPERS.fetch_add(1, SeqCst);
    let mut held = WAKE.0.lock().unwrap_or_else(|e| e.into_inner());
    while !ready() {
        held = WAKE
            .1
            .wait_timeout(held, std::time::Duration::from_millis(1))
            .unwrap_or_else(|e| e.into_inner())
            .0;
    }
    drop(held);
    SLEEPERS.fetch_sub(1, SeqCst);
}

/// Wakes the sleepers, after a store one of them may wait for (`SeqCst`).
/// One load when nobody sleeps.
#[inline]
fn wake_sleepers() {
    if SLEEPERS.load(SeqCst) != 0 {
        wake_sleepers_slow();
    }
}

#[cold]
fn wake_sleepers_slow() {
    let _held = WAKE.0.lock().unwrap_or_else(|e| e.into_inner());
    WAKE.1.notify_all();
}

/// Ticket reservations for one in-place write batch. Reserved non-blockingly
/// under `FEED`, waited on and released outside `FEED`.
pub(super) struct WriteTickets {
    tickets: smallvec::SmallVec<[(u16, u64); 4]>,
    waited: bool,
    released: bool,
}

impl WriteTickets {
    /// Wait until every earlier write touching any bucket in this reservation
    /// has drained its write-combining stores.
    pub(super) fn wait(&mut self) {
        if self.waited {
            return;
        }
        for &(bucket, ticket) in &self.tickets {
            let done = &WRITE_ORDER_BUCKETS[bucket as usize].done;
            if done.load(Acquire) == ticket {
                continue;
            }
            let began = stats().then(stat_now);
            let (mut yielded, mut slept) = (false, false);
            let mut spins = 0u32;
            while done.load(Acquire) != ticket {
                if spins < 2_000 {
                    spins += 1;
                    std::hint::spin_loop();
                } else if spins < 2_256 {
                    spins += 1;
                    yielded = true;
                    std::thread::yield_now();
                } else {
                    slept = true;
                    sleep_until(|| done.load(SeqCst) == ticket);
                }
            }
            if let Some(began) = began {
                let ns = stat_now() - began;
                STATS[S_TURN_WAITS].fetch_add(1, Relaxed);
                STATS[S_TURN_NS].fetch_add(ns, Relaxed);
                STATS[S_TURN_MAX].fetch_max(ns, Relaxed);
                STATS[S_TURN_YIELDED].fetch_add(yielded as u64, Relaxed);
                STATS[S_TURN_SLEPT].fetch_add(slept as u64, Relaxed);
            }
        }
        self.waited = true;
    }

    fn release_now(&mut self) {
        if self.released {
            return;
        }
        self.released = true;
        for &(bucket, ticket) in &self.tickets {
            WRITE_ORDER_BUCKETS[bucket as usize].done.store(ticket + 1, SeqCst);
        }
        wake_sleepers();
    }
}

impl Drop for WriteTickets {
    fn drop(&mut self) {
        if !self.released {
            if !self.waited {
                self.wait();
            }
            self.release_now();
        }
    }
}

/// Raised at each cut, under the feed's lock; writes in place decided under
/// it are counted in [`WRITING`] by its parity until their bytes are written.
static EPOCH: AtomicU64 = AtomicU64::new(0);
static WRITING: [AtomicU64; 2] = [const { AtomicU64::new(0) }; 2];

/// Writes in place and bytes; announcements queued instead because of a
/// mark (copy pending, submission in flight) and bytes; since the last line.
static COUNTS: [AtomicU64; 6] = [const { AtomicU64::new(0) }; 6];

/// `LARP_HEAP_DIRECT_STATS=1` (diagnostic, default off): the meter's second
/// line. Why an announcement was queued for a submission in flight (the
/// post-cut window against a stripe's mark), how long the window stays open
/// and where (the cut's wait for the bytes of writes in place), and how
/// often a write in place waited for its turn. Read once.
pub(super) fn stats() -> bool {
    static ON: OnceLock<bool> = OnceLock::new();
    *ON.get_or_init(|| std::env::var("LARP_HEAP_DIRECT_STATS").is_ok_and(|v| v.trim() == "1"))
}

const S_POST_CUT: usize = 0;
const S_WINDOWS: usize = 1;
const S_WINDOW_NS: usize = 2;
const S_WINDOW_MAX: usize = 3;
const S_CUT_WAIT_NS: usize = 4;
const S_CUT_WAIT_MAX: usize = 5;
const S_CUT_YIELDED: usize = 6;
const S_CUT_SLEPT: usize = 7;
const S_TURN_WAITS: usize = 8;
const S_TURN_NS: usize = 9;
const S_TURN_YIELDED: usize = 10;
const S_TURN_SLEPT: usize = 11;
const S_ALL_BUCKETS: usize = 12;
const S_TURN_MAX: usize = 13;
const S_POST_CUT_BYTES: usize = 14;
static STATS: [AtomicU64; 15] = [const { AtomicU64::new(0) }; 15];
/// When the newest cut began, in nanoseconds of [`stat_now`] (0: none open).
static CUT_AT: AtomicU64 = AtomicU64::new(0);

fn stat_now() -> u64 {
    static T0: OnceLock<std::time::Instant> = OnceLock::new();
    T0.get_or_init(std::time::Instant::now).elapsed().as_nanos() as u64 + 1
}

/// Whether writes in place are in use (the heap is in card memory the CPU
/// maps and was filled): one load.
pub(super) fn in_use() -> bool {
    MARKS.get().is_some()
}

/// The heap's `heap_len` bytes went up whole by a queued copy (the first
/// fill): every stripe waits for its cut.
pub(super) fn start(heap_len: usize) {
    let _ = MARKS.set(Marks::new(heap_len));
}

/// Whether a cut submission has not been handed to the card yet (P0,
/// #5707): writes in place must fall back to their queued copies meanwhile.
pub(super) fn post_cut() -> bool {
    CUT.load(Acquire) != EXECUTED.load(Acquire)
}

/// Under the feed lock. Do not count the decision yet: allocation
/// outside the lock may require a retry with a different verdict.
pub(super) fn verdict(from: usize, to: usize) -> Verdict {
    let Some(m) = MARKS.get() else { return Verdict::CopyPending };
    // A write after a cut could land ahead of that submission's reads.
    if post_cut() {
        if stats() {
            STATS[S_POST_CUT].fetch_add(1, Relaxed);
            STATS[S_POST_CUT_BYTES].fetch_add((to - from) as u64, Relaxed);
        }
        return Verdict::InFlight;
    }
    m.check(from, to, crate::host::finished(), CUT.load(Relaxed))
}

/// Only a successful staging snapshot counts as a queued fallback.
pub(super) fn fallback(verdict: Verdict, bytes: u64) {
    match verdict {
        Verdict::InPlace => {}
        Verdict::CopyPending => {
            COUNTS[2].fetch_add(1, Relaxed);
            COUNTS[3].fetch_add(bytes, Relaxed);
        }
        Verdict::InFlight => {
            COUNTS[4].fetch_add(1, Relaxed);
            COUNTS[5].fetch_add(bytes, Relaxed);
        }
    }
}

/// Heap offsets `[from, to)` are to be written in place: marked, under the
/// feed's lock.
pub(super) fn wrote(from: usize, to: usize) {
    COUNTS[0].fetch_add(1, Relaxed);
    COUNTS[1].fetch_add((to - from) as u64, Relaxed);
    if let Some(m) = MARKS.get() {
        m.wrote(from, to, CUT.load(Relaxed));
    }
}

/// Heap offsets `[from, to)` were queued for a copy. Under the feed's lock.
pub(super) fn queued(from: usize, to: usize) {
    if let Some(m) = MARKS.get() {
        m.queued(from, to);
    }
}

/// Submission `number`'s take of the queued copies (heap-relative offsets).
/// Under the feed's lock.
pub(super) fn sent(ranges: impl Iterator<Item = (u64, u64)>, number: u64) {
    if let Some(m) = MARKS.get() {
        m.sent(ranges, number);
    }
}

/// `n` writes in place decided under the feed's lock (held): counted until
/// their bytes are written ([`written`]); the epoch to give it.
pub(super) fn writing(n: usize) -> u64 {
    let epoch = EPOCH.load(Relaxed);
    WRITING[(epoch & 1) as usize].fetch_add(n as u64, Release);
    epoch
}

/// Drains CPU write-combining stores so bytes land in VRAM before later
/// writers or the GPU read them.
#[inline]
fn wc_drain_fence() {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: `SFENCE` only orders the CPU's own stores; no memory is
    // touched.
    unsafe {
        std::arch::x86_64::_mm_sfence()
    };
    #[cfg(not(target_arch = "x86_64"))]
    std::sync::atomic::fence(std::sync::atomic::Ordering::SeqCst);
}

/// The `n` writes of `epoch` ([`writing`]) have their bytes in the card
/// buffer. The fence drains the processor's write-combining buffers first:
/// an `SFENCE` on x86-64 (cheaper than a full `SeqCst` fence, and enough:
/// only the CPU's WC stores must land before the GPU is told), a `SeqCst`
/// fence elsewhere.
pub(super) fn written(epoch: u64, n: usize) {
    wc_drain_fence();
    WRITING[(epoch & 1) as usize].fetch_sub(n as u64, SeqCst);
    wake_sleepers();
}

/// Finishes a ticket-ordered in-place heap write batch with a single WC drain
/// fence, releases its bucket tickets so waiting overlapping writers can start,
/// and retires the `n` writes from `epoch`.
pub(super) fn finish_write(mut tickets: WriteTickets, epoch: u64, n: usize) {
    wc_drain_fence();
    WRITING[(epoch & 1) as usize].fetch_sub(n as u64, SeqCst);
    tickets.release_now();
}

/// Submission `number` is past its last take of the feed's copies, under the
/// feed's lock (held when the heap is written in place; with buffer objects'
/// writes in place alone, not needed: theirs are decided under their own
/// lock and written inside the close's call): from here on a write in place
/// is first seen by the next one. The epoch whose writes the cut waits for
/// ([`wait_written`]).
pub(super) fn cut_locked(number: u64) -> u64 {
    if stats() {
        CUT_AT.store(stat_now(), Relaxed);
    }
    CUT.fetch_max(number, Relaxed);
    EPOCH.fetch_add(1, Relaxed)
}

/// The newest host submission past its cut ([`cut_locked`]).
pub(super) fn cut_now() -> u64 {
    CUT.load(Relaxed)
}

/// Submission `number`'s lists were handed to the card: from here on a write
/// decided in place is first seen by a later submission, so the post-cut
/// window closes. Fired on every path past the cut (a guard in
/// `Host::submit`); `fetch_max` so a stale fire can never move it back.
pub(super) fn executed(number: u64) {
    EXECUTED.fetch_max(number, Relaxed);
    if stats() {
        let at = CUT_AT.swap(0, Relaxed);
        if at != 0 {
            let ns = stat_now() - at;
            STATS[S_WINDOWS].fetch_add(1, Relaxed);
            STATS[S_WINDOW_NS].fetch_add(ns, Relaxed);
            STATS[S_WINDOW_MAX].fetch_max(ns, Relaxed);
        }
    }
}

/// The cut's second epoch bump, for object-direct closes: call while holding
/// `OWNED_SENDS` (`crate::shadow`), after [`cut_locked`]. Closes enter their
/// write epoch under that same lock, so one is either counted in an epoch
/// the cut waits for or enters the next one (decided after the cut, hence
/// covered by the [`post_cut`] gate). Returns the waited epoch.
pub(super) fn bump_epoch_locked() -> u64 {
    EPOCH.fetch_add(1, Relaxed)
}

/// Reserves non-blocking per-bucket tickets for an in-place write batch whose
/// heap-relative bytes cover `mask` ([`OrderMask::add`]). Must be called while
/// the feed's lock is held so ticket order matches decision order without ever
/// blocking inside the feed lock.
pub(super) fn reserve_write_order(mask: OrderMask) -> WriteTickets {
    let mut tickets = smallvec::SmallVec::new();
    if mask == OrderMask::ALL && stats() {
        STATS[S_ALL_BUCKETS].fetch_add(1, Relaxed);
    }
    for bucket in mask.buckets() {
        let ticket = WRITE_ORDER_BUCKETS[bucket].next.fetch_add(1, Relaxed);
        tickets.push((bucket as u16, ticket));
    }
    WriteTickets { tickets, waited: false, released: false }
}

/// Waits until the writes in place of `epoch` (decided before its cut) have
/// their bytes in the card buffer: a short spin, then yields, then 1 ms sleep
/// backoff to avoid Windows priority-inversion starvation. The feed's lock is
/// not held.
pub(super) fn wait_written(epoch: u64) {
    let writing = &WRITING[(epoch & 1) as usize];
    if writing.load(Acquire) == 0 {
        return;
    }
    let began = stats().then(stat_now);
    let (yielded, slept) = wait_written_slow(writing);
    if let Some(began) = began {
        let ns = stat_now() - began;
        STATS[S_CUT_WAIT_NS].fetch_add(ns, Relaxed);
        STATS[S_CUT_WAIT_MAX].fetch_max(ns, Relaxed);
        STATS[S_CUT_YIELDED].fetch_add(yielded as u64, Relaxed);
        STATS[S_CUT_SLEPT].fetch_add(slept as u64, Relaxed);
    }
}

/// [`wait_written`] past its first look; whether it yielded and slept.
fn wait_written_slow(writing: &AtomicU64) -> (bool, bool) {
    for _ in 0..2_000 {
        if writing.load(Acquire) == 0 {
            return (false, false);
        }
        std::hint::spin_loop();
    }
    let mut yields = 0u32;
    while writing.load(Acquire) != 0 {
        if yields < 256 {
            yields += 1;
            std::thread::yield_now();
        } else {
            sleep_until(|| writing.load(SeqCst) == 0);
            return (true, true);
        }
    }
    (true, false)
}

/// The meter's line (`heapfeed::line`), when in use.
pub(super) fn line(frames: f64) {
    let c: [u64; 6] = std::array::from_fn(|i| COUNTS[i].swap(0, Relaxed));
    if MARKS.get().is_none() {
        return;
    }
    let all = c[0] + c[2] + c[4];
    tracing::info!(
        "the fed graphics heap written in place (LARP_HEAP_DIRECT=1) per frame: {:.0} ranges ({:.2} MB); \
         queued instead, a copy into the stripe still pending {:.1} ({:.3} MB), \
         the stripe seen by a submission in flight {:.1} ({:.3} MB); {:.2} % in place",
        c[0] as f64 / frames,
        c[1] as f64 / 1e6 / frames,
        c[2] as f64 / frames,
        c[3] as f64 / 1e6 / frames,
        c[4] as f64 / frames,
        c[5] as f64 / 1e6 / frames,
        if all == 0 { 0.0 } else { 100.0 * c[0] as f64 / all as f64 },
    );
    if stats() {
        let s: [u64; 15] = std::array::from_fn(|i| STATS[i].swap(0, Relaxed));
        let ms = |ns: u64| ns as f64 / 1e6;
        tracing::info!(
            "the fed graphics heap, why queued and what waited (LARP_HEAP_DIRECT_STATS=1) per frame: \
             in_flight_by_window={:.1} ({:.3} MB) in_flight_by_stripe={:.1}; windows={:.2} window_ms={:.3} window_max_ms={:.3}; \
             cut_wait_ms={:.3} cut_wait_max_ms={:.3} cut_yielded={:.2} cut_slept={:.2}; \
             turn_waits={:.1} turn_wait_ms={:.3} turn_wait_max_ms={:.3} turn_yielded={:.2} turn_slept={:.2} all_buckets={:.1}",
            s[S_POST_CUT] as f64 / frames,
            s[S_POST_CUT_BYTES] as f64 / 1e6 / frames,
            c[4].saturating_sub(s[S_POST_CUT]) as f64 / frames,
            s[S_WINDOWS] as f64 / frames,
            ms(s[S_WINDOW_NS]) / frames,
            ms(s[S_WINDOW_MAX]),
            ms(s[S_CUT_WAIT_NS]) / frames,
            ms(s[S_CUT_WAIT_MAX]),
            s[S_CUT_YIELDED] as f64 / frames,
            s[S_CUT_SLEPT] as f64 / frames,
            s[S_TURN_WAITS] as f64 / frames,
            ms(s[S_TURN_NS]) / frames,
            ms(s[S_TURN_MAX]),
            s[S_TURN_YIELDED] as f64 / frames,
            s[S_TURN_SLEPT] as f64 / frames,
            s[S_ALL_BUCKETS] as f64 / frames,
        );
    }
}

#[cfg(test)]
mod tests {
    use super::{Marks, PENDING, SPAN, Verdict, mapped_heap_allowed, may_write};

    #[test]
    fn pending_copy_after_a_busy_stripe_still_takes_priority() {
        let m = Marks::new(3 * SPAN);
        m.sent(std::iter::once((0, (2 * SPAN) as u64)), 1);
        m.wrote(0, SPAN, 1);
        assert_eq!(m.check(0, 2 * SPAN, 1, 2), Verdict::InFlight);
        assert_eq!(m.check(0, 3 * SPAN, 1, 2), Verdict::CopyPending);
        assert_eq!(m.check(0, 4 * SPAN, 2, 2), Verdict::CopyPending);
    }

    #[test]
    fn a_pending_copy_keeps_the_stripe_queued() {
        // Copy cut by submission 10; 9 finished: not yet run.
        assert!(!may_write(10, 0, 9, 9));
        assert!(!may_write(10, 0, 9, 12));
        // 10 finished: the copy has run.
        assert!(may_write(10, 0, 10, 12));
        // Not cut yet: never landed, whatever has finished.
        assert!(!may_write(PENDING, 0, u64::MAX - 1, u64::MAX - 1));
    }

    #[test]
    fn a_submission_in_flight_that_sees_the_stripe_keeps_it_queued() {
        // Written in place for submission 7, which is cut (7) and not finished (6).
        assert!(!may_write(0, 7, 6, 7));
        // Not yet cut (waiting in submit-ahead's line, say): more writes for it are fine.
        assert!(may_write(0, 7, 6, 6));
        // Finished: fine.
        assert!(may_write(0, 7, 7, 9));
    }

    #[test]
    fn untouched_stripes_are_written_in_place() {
        assert!(may_write(0, 0, 0, 0));
        assert!(may_write(3, 2, 5, 8));
    }

    #[test]
    fn a_copy_not_cut_yet_holds_past_finished_submissions() {
        let m = Marks::new(4 * SPAN);
        m.sent([(0, 4 * SPAN as u64)].into_iter(), 10);
        m.queued(SPAN + 5, SPAN + 9);
        assert_eq!(m.check(SPAN, SPAN + 16, 11, 11), Verdict::CopyPending);
        assert_eq!(m.check(0, 16, 11, 11), Verdict::InPlace);
        m.sent([((SPAN + 5) as u64, 4)].into_iter(), 12);
        assert_eq!(m.check(SPAN, SPAN + 16, 11, 12), Verdict::CopyPending);
        assert_eq!(m.check(SPAN, SPAN + 16, 12, 12), Verdict::InPlace);
        // A range over two stripes is held by either.
        assert_eq!(m.check(SPAN - 4, SPAN + 4, 11, 12), Verdict::CopyPending);
    }

    #[test]
    fn queued_tail_holds_the_next_stripe_through_the_merged_copy() {
        let marks = Marks::new(3 * SPAN);
        marks.sent([(0, 3 * SPAN as u64)].into_iter(), 1);
        marks.queued(SPAN - 16, SPAN);
        assert_eq!(marks.check(SPAN, SPAN + 1, 1, 1), Verdict::InPlace);
        marks.queued(SPAN, SPAN + 8);
        assert_eq!(marks.check(SPAN + 4, SPAN + 8, 1, 1), Verdict::CopyPending);
        marks.sent([((SPAN - 16) as u64, 24)].into_iter(), 2);
        assert_eq!(marks.check(SPAN, SPAN + 8, 1, 2), Verdict::CopyPending);
        assert_eq!(marks.check(SPAN, SPAN + 8, 2, 2), Verdict::InPlace);
        assert_eq!(marks.check(2 * SPAN, 3 * SPAN, 1, 2), Verdict::InPlace);
    }

    #[test]
    fn the_first_fill_holds_every_stripe_until_it_has_run() {
        let m = Marks::new(3 * SPAN + 1);
        assert_eq!(m.check(0, 1, 50, 50), Verdict::CopyPending);
        assert_eq!(m.check(3 * SPAN, 3 * SPAN + 1, 50, 50), Verdict::CopyPending);
        m.sent([(0, (3 * SPAN + 1) as u64)].into_iter(), 51);
        assert_eq!(m.check(0, 3 * SPAN + 1, 50, 51), Verdict::CopyPending);
        assert_eq!(m.check(0, 3 * SPAN + 1, 51, 51), Verdict::InPlace);
        // Past the heap: not in place.
        assert_eq!(m.check(4 * SPAN, 4 * SPAN + 1, 51, 51), Verdict::CopyPending);
    }

    #[test]
    fn a_write_in_place_holds_its_stripe_while_its_first_viewer_runs() {
        let m = Marks::new(2 * SPAN);
        m.sent([(0, 2 * SPAN as u64)].into_iter(), 1);
        // Written with submissions cut up to 7: 8 sees it first.
        m.wrote(10, 20, 7);
        // 8 not cut (its call waits in submit-ahead's line): still in place.
        assert_eq!(m.check(0, 30, 7, 7), Verdict::InPlace);
        // 8 cut and running: queued.
        assert_eq!(m.check(0, 30, 7, 8), Verdict::InFlight);
        // The other stripe is free.
        assert_eq!(m.check(SPAN, SPAN + 30, 7, 8), Verdict::InPlace);
        // 8 finished.
        assert_eq!(m.check(0, 30, 8, 9), Verdict::InPlace);
        // A copy queued meanwhile wins over the in-flight reason.
        m.wrote(10, 20, 9);
        m.queued(0, 4);
        assert_eq!(m.check(0, 30, 9, 10), Verdict::CopyPending);
    }

    #[test]
    fn the_first_viewer_is_the_queued_copys_submission_under_submit_ahead() {
        let m = Marks::new(SPAN);
        let mut x = 0x2545_F491_4F6C_DD1Du64;
        let (mut cut, mut calls) = (0u64, 0u64);
        let mut line: std::collections::VecDeque<u64> = std::collections::VecDeque::new();
        let mut waiting: Vec<(u64, Option<u64>)> = Vec::new();
        let mut seen_by_waiting_call = 0;
        for _ in 0..20_000 {
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            match x % 7 {
                0 | 1 => {
                    calls += 1;
                    line.push_back(calls);
                }
                2..=4 if !line.is_empty() || x.is_multiple_of(5) => {
                    let call = line.pop_front();
                    cut += 1;
                    for (marked, oldest) in waiting.drain(..) {
                        assert_eq!(marked, cut, "the queued copy would go with cut {cut}");
                        if oldest.is_some() {
                            assert_eq!(call, oldest, "a call made before the write gets its bytes");
                            seen_by_waiting_call += 1;
                        }
                    }
                }
                _ => {
                    m.wrote(0, 8, cut);
                    waiting.push((m.stripes[0].direct.load(std::sync::atomic::Ordering::Relaxed), line.front().copied()));
                }
            }
        }
        assert!(seen_by_waiting_call > 0);
    }

    #[test]
    fn no_upload_heaps_falls_back_to_the_copy_queue() {
        assert!(!mapped_heap_allowed(false));
        assert!(mapped_heap_allowed(true));
    }

    #[test]
    fn post_cut_window_and_epoch_wait() {
        use std::sync::atomic::Ordering::Relaxed;
        // P0: CUT past EXECUTED reads as post-cut until the execute fires.
        // (Kept in one test so no other test can interleave on the globals.)
        let cut = super::CUT.load(Relaxed).max(super::EXECUTED.load(Relaxed)) + 1;
        super::cut_locked(cut);
        assert!(super::post_cut(), "a cut without an execute must read as post-cut");
        super::executed(cut);
        assert!(!super::post_cut(), "the execute must close the window");
        // P2: the shared epoch carries an in-flight write past a cut: the
        // cut's waited epoch is the entered one, and its wait blocks until
        // the bytes land. (This is the exact pattern `objdirect::written`
        // and `heapfeed::cut` use.)
        let epoch = super::writing(1);
        let waited = super::cut_locked(super::CUT.load(Relaxed) + 1);
        assert_eq!(waited, epoch);
        std::thread::scope(|s| {
            let waiter = s.spawn(|| super::wait_written(waited));
            std::thread::sleep(std::time::Duration::from_millis(20));
            assert!(!waiter.is_finished(), "the cut must wait for the entered write's bytes");
            super::written(epoch, 1);
            waiter.join().unwrap();
        });
        // Leave no trace: close the second cut's window again.
        super::executed(super::CUT.load(Relaxed));
        assert!(!super::post_cut());
    }

    fn order(from: usize, to: usize) -> super::OrderMask {
        let mut m = super::OrderMask::default();
        m.add(from, to);
        m
    }

    fn of(buckets: &[usize]) -> super::OrderMask {
        let mut m = super::OrderMask::default();
        for &b in buckets {
            m.0[b / 64] |= 1u64 << (b % 64);
        }
        m
    }

    #[test]
    fn order_mask_covers_exact_pieces_and_saturates_wide_ranges() {
        use super::{ORDER_SPAN, OrderMask, WRITE_BUCKETS};
        assert_eq!(order(100, 100), OrderMask::default());
        assert_eq!(order(0, 1), of(&[0]));
        assert_eq!(order(0, ORDER_SPAN), of(&[0]));
        assert_eq!(order(ORDER_SPAN - 1, ORDER_SPAN + 1), of(&[0, 1]));
        // Wrap-around from the last bucket to bucket 0.
        let last = WRITE_BUCKETS - 1;
        assert_eq!(order(last * ORDER_SPAN + 10, WRITE_BUCKETS * ORDER_SPAN + 10), of(&[last, 0]));
        // One piece short of them all: every bucket but one.
        let almost = order(5 * ORDER_SPAN, (WRITE_BUCKETS + 4) * ORDER_SPAN);
        assert_eq!(almost.buckets().count(), WRITE_BUCKETS - 1);
        assert!(almost.buckets().all(|b| b != 4));
        // As many pieces as buckets, or more: all of them.
        assert_eq!(order(0, WRITE_BUCKETS * ORDER_SPAN), OrderMask::ALL);
        assert_eq!(order(17 * ORDER_SPAN, 3000 * ORDER_SPAN), OrderMask::ALL);
        assert_eq!(OrderMask::ALL.buckets().count(), WRITE_BUCKETS);
        // A batch's ranges add up, and the buckets come lowest first.
        let mut batch = order(3 * ORDER_SPAN, 3 * ORDER_SPAN + 8);
        batch.add(40 * ORDER_SPAN, 41 * ORDER_SPAN + 1);
        assert_eq!(batch.buckets().collect::<Vec<_>>(), [3, 40, 41]);
    }

    #[test]
    fn overlapping_writes_always_share_a_bucket() {
        // Whatever their sizes and wherever they sit, two ranges with a byte
        // in common have a bucket in common: the order between them holds.
        let mut seed = 0x9e37_79b9_7f4a_7c15u64;
        let mut next = |below: usize| {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            (seed % below as u64) as usize
        };
        for _ in 0..20_000 {
            let a = next(170 << 20);
            let a_big = next(4) == 0;
            let a_len = 1 + next(if a_big { 2 << 20 } else { 6 * 1024 });
            // A second range that starts inside the first.
            let b = a + next(a_len);
            let b_big = next(4) == 0;
            let b_len = 1 + next(if b_big { 2 << 20 } else { 6 * 1024 });
            let (x, y) = (order(a, a + a_len), order(b, b + b_len));
            assert!(x.0.iter().zip(y.0).any(|(p, q)| p & q != 0), "{a:#x}+{a_len:#x} {b:#x}+{b_len:#x}");
        }
    }

    #[test]
    fn a_sleeping_waiter_is_woken_by_the_write_it_waits_for() {
        // A writer holds bucket 20 long enough for the one behind it to go
        // to sleep; the release wakes it, and it never runs ahead.
        let mut first = super::reserve_write_order(of(&[20]));
        first.wait();
        let mut second = super::reserve_write_order(of(&[20]));
        let released = std::sync::atomic::AtomicBool::new(false);
        std::thread::scope(|s| {
            let behind = s.spawn(|| {
                second.wait();
                let after = released.load(std::sync::atomic::Ordering::SeqCst);
                drop(second);
                after
            });
            std::thread::sleep(std::time::Duration::from_millis(30));
            released.store(true, std::sync::atomic::Ordering::SeqCst);
            drop(first);
            assert!(behind.join().unwrap(), "the second write ran before the first was released");
        });
        // The cut's wait likewise: asleep until the epoch's bytes are written.
        let epoch = super::EPOCH.load(super::SeqCst) & 1;
        let writing = &super::WRITING[epoch as usize];
        writing.fetch_add(1, super::SeqCst);
        std::thread::scope(|s| {
            let cut = s.spawn(|| super::wait_written_slow(writing));
            std::thread::sleep(std::time::Duration::from_millis(30));
            writing.fetch_sub(1, super::SeqCst);
            super::wake_sleepers();
            let (yielded, slept) = cut.join().unwrap();
            assert!(yielded && slept);
        });
        assert_eq!(writing.load(super::SeqCst), 0);
    }

    #[test]
    fn striped_write_tickets_order_overlaps_and_parallelize_disjoint_buckets() {
        use std::sync::{Arc, Barrier, Mutex};
        // Serialized reservation (as under FEED) ensures overlapping multi-bucket
        // writes execute strictly in reservation order without deadlock.
        let reserve_lock = Arc::new(Mutex::new(()));
        let log = Arc::new(Mutex::new(Vec::<(usize, usize)>::new()));
        let barrier = Arc::new(Barrier::new(4));

        // 4 threads reserve overlapping pairs forming a cycle of buckets:
        // (0,1), (1,2), (2,3), (3,0). Strict reservation order breaks any cycle.
        let pairs = [(0usize, 1usize), (1, 2), (2, 3), (3, 0)];
        let reserved_order = Arc::new(Mutex::new(Vec::<usize>::new()));
        std::thread::scope(|s| {
            for (tid, (a, b)) in pairs.into_iter().enumerate() {
                let reserve_lock = Arc::clone(&reserve_lock);
                let log = Arc::clone(&log);
                let reserved_order = Arc::clone(&reserved_order);
                let barrier = Arc::clone(&barrier);
                s.spawn(move || {
                    let mask = of(&[a, b]);
                    let mut tickets = {
                        let _g = reserve_lock.lock().unwrap();
                        reserved_order.lock().unwrap().push(tid);
                        super::reserve_write_order(mask)
                    };
                    // All 4 threads release the reserve lock before anyone waits!
                    barrier.wait();
                    tickets.wait();
                    log.lock().unwrap().push((tid, 1));
                    std::thread::sleep(std::time::Duration::from_millis(2));
                    log.lock().unwrap().push((tid, 2));
                    drop(tickets);
                });
            }
        });
        let order = reserved_order.lock().unwrap();
        let events = log.lock().unwrap();
        // Adjacent overlapping threads in reservation order never interleave their copies.
        for pair in order.windows(2) {
            let first_end = events.iter().position(|&e| e == (pair[0], 2)).unwrap();
            let second_start = events.iter().position(|&e| e == (pair[1], 1)).unwrap();
            let (a0, b0) = pairs[pair[0]];
            let (a1, b1) = pairs[pair[1]];
            if a0 == a1 || a0 == b1 || b0 == a1 || b0 == b1 {
                assert!(first_end < second_start, "overlapping writes interleaved: {order:?} {events:?}");
            }
        }

        // Disjoint buckets (10 and 42) run in parallel while bucket 10 is held.
        let mut hold = super::reserve_write_order(of(&[10]));
        hold.wait();
        let disjoint_done = std::thread::scope(|s| {
            s.spawn(|| {
                let mut t = super::reserve_write_order(of(&[42]));
                t.wait();
                true
            })
            .join()
            .unwrap()
        });
        assert!(disjoint_done);
        drop(hold);
    }
}
