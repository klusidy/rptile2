// DMA buffer-management daemon for rp_oscilloscope.
//
// Scope, deliberately narrow (Plan.md Phase 3): owns only the time-critical
// arm -> wait-for-interrupt -> ack/re-arm sequence. Everything that isn't
// time-critical - channel routing, ramp_en, dec_factor, trig_mask/pre/
// post_samp - is board-service's job, written via the generic typed
// register endpoints *before* this process is spawned. Board-service isn't
// expected to read sample data through this process either: it mmaps the
// reserved DMA region itself (numpy, read-only) once this daemon reports
// done, so this binary never touches /dev/mem at all - only the
// oscilloscope's UIO register window.
//
// BOUNDED N-CHUNK CAPTURE (2026-08-25 addition): each active channel gets
// `chunks_per_channel` chunks of `chunk_bytes` each (<=16MB, the hardware's
// own ceiling - rp_dma_s2mm_ctrl.v only wires reg_buf_size[23:0]), laid out
// contiguously starting at --base-addr. The DMA hardware only ever has 2
// physical destination registers per channel (dma_dst_addr1/2_chN) - more
// than 2 chunks means this daemon reprograms the just-freed register to the
// *next* chunk's address every time a buffer completes, instead of the
// previous version's "ack exactly twice, then exit". chunks_per_channel=2
// (what every caller used before this addition) reduces to exactly the old
// behavior: chunk 0/1 are already programmed at start, so completing either
// one leaves no next_chunk_idx < addr_slots, meaning nothing ever gets
// reprogrammed - just acked once each, same as before.
//
// SINGLE-BUFFER CAPTURE, chunks_per_channel=1 (2026-08-26 addition): the
// hardware's own ping-pong is still always 2 physical buffers - there's no
// way to tell it "only use one" - but trig_post_samp (board-service's job,
// see _configure) can be sized to stop the sample source after exactly one
// buffer's worth, so the second physical buffer simply never receives real
// data: the FSM still autonomously "swaps" its addressing to buffer2 the
// moment buffer1 fills (that part happens regardless of whether any more
// samples are coming), but with the source already cut off, nothing more
// ever gets written there. `addr_slots` (see main() below) keeps buffer2's
// address genuinely distinct from buffer1's even though it's functionally
// a dead end, purely so that any samples still arriving after the swap
// (trig_post_samp's margin) cannot be written over buffer1's data - was
// live-preview's original motivation: filling a second buffer only to
// immediately discard it wastes real, if small, acquisition time for no
// reason once you're not going to look at it anyway.
//
// PER-CHANNEL chan_en, RTL-level (2026-08-26 - replaces the
// WARMUP_CHUNKS_PER_CHANNEL discard-and-compensate workaround this file
// carried for one day): dma_ctrl's STRT and event_ctrl's start/trig are
// GLOBAL registers, broadcast identically into every one of the 4 osc_top
// channel instances (rp_oscilloscope.sv - confirmed by direct RTL read, not
// assumed) - there was never a way to arm "just this channel". A channel
// left with a valid destination address from an earlier, different-
// channel-set capture (e.g. board-service's own live-preview loop, which
// only reprograms the channels it's currently using) would silently get
// re-armed too on the next capture and write its own real data straight
// into whatever memory that stale address pointed at - independently
// confirmed on real hardware (Scope module.md's 2026-08-26 "channel
// crossover" investigation): a channel-0-only ramp capture showed channel
// 1's real routed signal appearing mid-buffer, at exactly the byte offset
// channel 1's own leftover dma_dst_addr2 held from a prior preview run.
//
// This is very likely what the cold-start "first two buffers go silent"
// symptom the WARMUP_CHUNKS_PER_CHANNEL workaround was built around was
// actually reflecting, at least in part - a real per-channel arm gate,
// added directly in rp_dma_s2mm_ctrl.v (bit_start now ANDs in a new
// chan_en_i input, one per channel, threaded down from a new oscilloscope
// `chan_en` register - see regmap/oscilloscope.toml), makes that whole
// class of cross-channel interference structurally impossible instead of
// working around one symptom of it: a channel with chan_en=0 never leaves
// its DMA controller's IDLE state, full stop, regardless of what's sitting
// in its own dma_dst_addr1/2. So this version goes back to programming
// only the real, caller-visible chunks (no throwaway warmup pair at all)
// and instead writes `chan_en` - exactly the channels in --channels, every
// other bit 0 - immediately after RESET, before arming. If the underlying
// cold-start symptom is still reproducible with channel isolation now
// actually enforced at the RTL level, that's real signal that something
// else is going on and root-causing should resume; if it's gone, the
// cross-channel interference this file now prevents was likely the whole
// story.
//
// COMPLETION DETECTION - by the buffer-full flags, not by addresses. dma_sts packs 5 status bits per
// channel side by side (osc_regs.sv: [0] buffer 1 full, [1] buffer 2 full, [2]/[3] overflow, [4] selected
// buffer); a buffer's full flag is set when it has been filled and stays set until that buffer is
// acknowledged (dma_ack buf1/buf2 bit). An earlier version inferred completion from curr_wp ("the write
// pointer has moved past the end of this chunk's address range"). That only holds while addresses keep
// increasing: after the LAST buffer of a capture the DMA swaps to the other slot, which holds a LOWER
// address (chunk 0 after chunk 1, chunk N-2 after chunk N-1), so curr_wp jumped back, the last buffer
// looked "still filling", was never acknowledged, and the shared interrupt line stayed asserted - tens of
// thousands of wake-ups until the timeout, for every chunks_per_channel >= 2 (found 2026-11-26 on hardware:
// dma_sts showed buffer 2 full on all channels, curr_wp back at chunk 0's start).
//
// Per channel the buffers complete strictly alternately (slot 1, 2, 1, 2, ...), so only the flag of the
// slot expected next is checked; when it is set the chunk is complete, and every wake drains as many
// buffers as are already full (both, for small chunks), acknowledging each one before looking at the next.
// Acknowledgements (dma_ack) are per channel:
//   - the interrupt is acknowledged for every completed buffer;
//   - the BUFFER itself is acknowledged only when a further chunk is going to be written into it (its
//     address register is reprogrammed first, then the ack that frees it). A buffer that holds a finished
//     chunk with nothing left to capture is deliberately NOT acknowledged: the hardware then cannot reuse
//     it, so samples arriving after the last chunk (trig_post_samp's margin) are dropped instead of
//     overwriting the start of an older chunk that board-service has yet to read.
// After servicing, the flags are read again before waiting: an interrupt that came in between the read
// and the ack is cleared by that ack, but its flag is still set, so the repeat pass finds it.
//
// Chunks must not be so small that this userspace loop cannot free a buffer before the hardware needs it
// again (an 8 KB chunk is full after 33 us): the samples that arrive meanwhile are lost (buf1_lost /
// buf2_lost count them). board-service refuses multi-chunk captures with chunks shorter than
// MIN_MULTI_CHUNK_SECONDS for that reason.
//
// Arm (dma_ctrl RESET -> STRT|MODE_NORM, then event_ctrl start|trig) and
// the first waitForInterrupt() call happen back-to-back in this same
// process specifically to avoid a race: splitting "arm" into board-service
// and "wait" into this process, as two separate process lifetimes, would
// leave a subprocess-spawn-latency gap between the DMA starting and this
// process's first read() on the UIO fd - since a small buffer at ADC rate
// fills in low-single-digit milliseconds, that gap is not obviously safe
// to assume away. Keeping arm+wait atomic in one process sidesteps needing
// to verify UIO's pending-interrupt-across-process-boundary semantics.
//
// Reports one JSON line on stdout on exit, for board-service to parse
// rather than screen-scrape. Exit code 0 = every active channel reached
// chunks_per_channel before the timeout, 1 = timeout or a lower-level
// error (see the JSON's "error" field, or stderr for anything that
// couldn't even reach JSON output).
//
// Register semantics cross-checked against RTL, not guessed - see
// rptile2/Scope module.md ("RTL findings" + the 2026-08-20/21/25/26 addenda).

#include <algorithm>
#include <array>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

#include <fcntl.h>
#include <poll.h>
#include <sys/mman.h>
#include <unistd.h>

namespace {

constexpr const char* OSC_UIO_PATH = "/dev/uio/rp_oscilloscope@40100000";

// Byte offsets, from board-service/regmap/oscilloscope.json (v0.5.0, the
// 39-register common+per-channel layout - common registers at 0x100-0x130,
// then one uniform 0x20-strided block per channel from 0x200).
constexpr uint32_t REG_ACQ_CTRL = 0x100;   // 256 - reset/arm/stop pulses
constexpr uint32_t REG_SW_TRIG = 0x104;    // 260 - shared-trigger-bus bit 7 pulse
constexpr uint32_t REG_CHAN_CTRL = 0x11C;  // 284 - en_chN/ramp_chN/trig_edge_chN, shared register
constexpr uint32_t REG_DMA_CTRL = 0x128;   // 296 - start/reset command pulses
constexpr uint32_t REG_DMA_ACK = 0x12C;    // 300 - per-channel interrupt/buffer acknowledge pulses
constexpr uint32_t REG_DMA_STS = 0x130;    // 304 - 5 status bits per channel (see the file header)

// dma_sts: 5 bits per channel, [0] buffer 1 full, [1] buffer 2 full, [2]/[3] overflow, [4] selected buffer.
constexpr int DMA_STS_BITS_PER_CH = 5;
constexpr bool dmaStsBufFull(uint32_t sts, int ch, int slot) {
    return ((sts >> (ch * DMA_STS_BITS_PER_CH + (slot - 1))) & 1u) != 0;
}

constexpr std::array<uint32_t, 4> CH_DMA_DST_ADDR1 = {0x200, 0x220, 0x240, 0x260};
constexpr std::array<uint32_t, 4> CH_DMA_DST_ADDR2 = {0x204, 0x224, 0x244, 0x264};
constexpr std::array<uint32_t, 4> CH_BUF1_LOST = {0x208, 0x228, 0x248, 0x268};
constexpr std::array<uint32_t, 4> CH_BUF2_LOST = {0x20C, 0x22C, 0x24C, 0x26C};
constexpr std::array<uint32_t, 4> CH_CURR_WP = {0x210, 0x230, 0x250, 0x270};

// dma_ctrl / dma_ack bit layout, as osc_regs.sv actually decodes them (NOT
// the rp_dma_s2mm_ctrl.v internal command-word layout - osc_regs.sv builds
// that word itself from these two registers, and adds the DMA mode bit on
// its own from acq_cfg.stream_mode, so software never sends a mode bit).
//
// dma_ctrl: bit 0 = start, bit 1 = reset, both applied to every channel.
// (An earlier version of this file wrote the old, pre-restructure layout -
// bit 1 = interrupt ack, bits 2/3 = buffer acks, bit 4 = reset - into
// dma_ctrl. bit 1 is RESET there now, so every "acknowledge" it sent
// actually reset the DMA controller mid-capture, and its bit-4 "reset"
// was decoded by nothing at all.)
constexpr uint32_t DMA_CTRL_START = 1u << 0;
constexpr uint32_t DMA_CTRL_RESET = 1u << 1;

// dma_ack: per-channel, one bit per channel in each group of four.
constexpr uint32_t dmaAckIntr(int ch) { return 1u << (0 * 4 + ch); }
constexpr uint32_t dmaAckBuf1(int ch) { return 1u << (1 * 4 + ch); }
constexpr uint32_t dmaAckBuf2(int ch) { return 1u << (2 * 4 + ch); }

// acq_ctrl write bits (osc_regs.sv, self-clearing pulses) - reset/arm/stop
// ONLY. There is no combined "trig" bit anymore (the pre-restructure
// register had one; the current 39-register map removed it): triggering
// is exclusively bus-based now, via trig_mask (board-service's job, set
// before this process is spawned - see _configure()) and REG_SW_TRIG
// below, which is this module's own dedicated bit [7] source on that bus.
// With trig_pre_samp=0 (also board-service's job), osc_acquire's FSM is
// IDLE -> (arm) -> POST_SAMP_WAIT_TRIG -> (bus trigger) -> POST_SAMP_FILL
// (see osc_aquire.v).
constexpr uint32_t ACQ_RESET = 1u << 0;
constexpr uint32_t ACQ_ARM = 1u << 1;
constexpr uint32_t ACQ_STOP = 1u << 2;

// sw_trig (REG_SW_TRIG) is a plain 1-bit self-clearing pulse register, not
// a bitfield of a shared register - write 1 to fire it.
constexpr uint32_t SW_TRIG_PULSE = 1u << 0;

// chan_ctrl (REG_CHAN_CTRL) bit layout - en_ch0-3 are bits [3:0], but this
// is now a SHARED register also carrying ramp_ch0-3 [7:4] and
// trig_edge_ch0/1 [9:8] (board-service's own _configure()/GUI may have
// already written those bits before this process starts) - so this can
// never be a blind full-register write the way the old standalone chan_en
// register allowed. See main()'s own read-modify-write for the actual use.
constexpr uint32_t CHAN_CTRL_EN_MASK = 0xF;  // bits [3:0]

void die(const std::string& what) {
    throw std::runtime_error(what + ": " + std::strerror(errno));
}

// Owns the UIO fd for the whole process lifetime - both the register mmap
// and the interrupt unmask/wait live on this one fd, matching the UIO
// kernel API (same fd for both), and matching the vendor's own
// COscilloscope::wait() pattern (write(fd,1) unmask, blocking read()).
class UioRegs {
public:
    explicit UioRegs(const std::string& path) {
        fd_ = open(path.c_str(), O_RDWR | O_SYNC);
        if (fd_ < 0) die("open " + path);

        char link[256];
        ssize_t n = readlink(path.c_str(), link, sizeof(link) - 1);
        if (n < 0) die("readlink " + path);
        link[n] = 0;
        std::string target = link;  // "../uioN"
        std::string uio_name = target.substr(target.rfind('/') + 1);

        std::string size_path = "/sys/class/uio/" + uio_name + "/maps/map0/size";
        FILE* f = fopen(size_path.c_str(), "r");
        if (!f) die("open " + size_path);
        unsigned long sz = 0;
        if (fscanf(f, "%lx", &sz) != 1) { fclose(f); throw std::runtime_error("bad map size in " + size_path); }
        fclose(f);
        map_size_ = sz;

        base_ = mmap(nullptr, map_size_, PROT_READ | PROT_WRITE, MAP_SHARED, fd_, 0);
        if (base_ == MAP_FAILED) die("mmap " + path);
    }

    ~UioRegs() {
        if (base_ && base_ != MAP_FAILED) munmap(base_, map_size_);
        if (fd_ >= 0) close(fd_);
    }

    UioRegs(const UioRegs&) = delete;
    UioRegs& operator=(const UioRegs&) = delete;

    uint32_t read(uint32_t offset) const {
        return *reinterpret_cast<volatile uint32_t*>(static_cast<uint8_t*>(base_) + offset);
    }

    void write(uint32_t offset, uint32_t value) {
        *reinterpret_cast<volatile uint32_t*>(static_cast<uint8_t*>(base_) + offset) = value;
    }

    // Blocks until the next interrupt (or returns false on timeout).
    // Matches vendor COscilloscope::wait(): write 1 to unmask, then a
    // blocking read() for the pending-interrupt count.
    bool waitForInterrupt(int timeout_ms) {
        uint32_t unmask = 1;
        if (::write(fd_, &unmask, sizeof(unmask)) != sizeof(unmask)) die("uio unmask write");

        pollfd pfd{fd_, POLLIN, 0};
        int rc = poll(&pfd, 1, timeout_ms);
        if (rc == 0) return false;  // timeout
        if (rc < 0) die("poll uio fd");

        uint32_t count = 0;
        ssize_t n = ::read(fd_, &count, sizeof(count));
        if (n != sizeof(count)) die("uio interrupt read");
        return true;
    }

private:
    int fd_ = -1;
    void* base_ = nullptr;
    size_t map_size_ = 0;
};

struct Args {
    std::vector<int> channels = {0};
    uint64_t base_addr = 0;
    uint64_t chunk_bytes = 0;
    int chunks_per_channel = 2;
    int timeout_ms = 5000;
    // GUI trigger-config pass (2026-09-01, corrected same day - see the
    // "single bus event can't serve as both arm and trigger" bug this
    // replaced): event_ctrl's START bit is now ALWAYS written, unconditionally
    // - osc_acquire.v's FSM only ever leaves IDLE on ctl_start, and arming
    // "whenever ready to receive data" (not gated on any real condition) is
    // exactly what board-service's own trig_mask_chN-only (not start_mask)
    // config now expects. This flag controls only whether event_ctrl's TRIG
    // bit is ALSO forced: true (default, matches every pre-2026-09-01
    // caller's behavior unchanged) starts recording immediately, same cycle
    // as arming. false leaves TRIG unforced and relies purely on whatever
    // trig_mask_chN board-service already programmed (via _configure,
    // before this process was spawned) to fire ctl_trig off the shared
    // trigger bus (Plan.md decision #43) once armed - board-service passes
    // false exactly when the user has selected a real trigger source (not
    // "immediate") via /api/scope/trigger-source. Whichever path is taken,
    // the rest of this process (wait for interrupt, ack, ping-pong) is
    // identical - the trigger bus's own hardware naturally "disarms" during
    // an active acquisition (osc_acquire's FSM doesn't re-check ctl_trig
    // until the current capture finishes), so no extra rearm/disarm logic
    // is needed here either way.
    bool immediate_trigger = true;
};

Args parseArgs(int argc, char** argv) {
    Args a;
    bool got_base = false, got_chunk_bytes = false;
    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        if (arg == "--channels" && i + 1 < argc) {
            a.channels.clear();
            std::string list = argv[++i];
            size_t pos = 0;
            while (pos < list.size()) {
                size_t comma = list.find(',', pos);
                a.channels.push_back(std::stoi(list.substr(pos, comma - pos)));
                if (comma == std::string::npos) break;
                pos = comma + 1;
            }
        } else if (arg == "--base-addr" && i + 1 < argc) {
            a.base_addr = std::stoull(argv[++i], nullptr, 0);
            got_base = true;
        } else if (arg == "--chunk-bytes" && i + 1 < argc) {
            a.chunk_bytes = std::stoull(argv[++i], nullptr, 0);
            got_chunk_bytes = true;
        } else if (arg == "--chunks-per-channel" && i + 1 < argc) {
            a.chunks_per_channel = std::stoi(argv[++i]);
        } else if (arg == "--timeout-ms" && i + 1 < argc) {
            a.timeout_ms = std::stoi(argv[++i]);
        } else if (arg == "--immediate-trigger" && i + 1 < argc) {
            a.immediate_trigger = std::stoi(argv[++i]) != 0;
        } else {
            std::fprintf(stderr, "unknown arg: %s\n", arg.c_str());
            std::exit(2);
        }
    }
    if (!got_base || !got_chunk_bytes) {
        std::fprintf(stderr, "--base-addr and --chunk-bytes are required\n");
        std::exit(2);
    }
    if (a.chunks_per_channel < 1) {
        std::fprintf(stderr, "--chunks-per-channel must be >= 1\n");
        std::exit(2);
    }
    return a;
}

// Address of chunk `chunk_index` (0-based, wrapped mod addr_slots - see the
// file header's forward-compatibility note) for the channel at position
// `channel_pos` (0-based index into the --channels list, in the order
// given - NOT the physical channel number). `addr_slots` is the number of
// physical address slots to lay out (see main()'s own comment on why this
// isn't always just args.chunks_per_channel - 2026-08-26, single-buffer
// captures). Must match board-service's own _compute_layout exactly, since
// board-service reads the captured data back afterward using the same
// formula independently (the daemon can't ask board-service mid-capture -
// no live control channel).
uint64_t chunkAddr(const Args& args, int addr_slots, int channel_pos, int chunk_index) {
    uint64_t channel_pool_bytes = static_cast<uint64_t>(addr_slots) * args.chunk_bytes;
    int wrapped = chunk_index % addr_slots;
    return args.base_addr + static_cast<uint64_t>(channel_pos) * channel_pool_bytes +
           static_cast<uint64_t>(wrapped) * args.chunk_bytes;
}

struct ChannelState {
    int active_slot = 1;         // the physical buffer (1 or 2) whose "full" flag is expected next
    int next_chunk_idx = 2;      // chunks 0 and 1 are already programmed as the initial addr1/addr2
    int completed_chunks = 0;
    bool done = false;
};

template <class Regs>
void printResultJson(bool ok, const char* error, const std::vector<int>& channels,
                      const std::map<int, ChannelState>& state, int chunks_per_channel, Regs* regs,
                      int interrupts_seen) {
    std::printf("{\"ok\":%s,\"error\":%s,\"interrupts_seen\":%d,\"dma_sts\":%u,\"channels\":{",
                ok ? "true" : "false", error ? ("\"" + std::string(error) + "\"").c_str() : "null",
                interrupts_seen, regs ? regs->read(REG_DMA_STS) : 0u);
    bool first = true;
    for (int ch : channels) {
        if (!first) std::printf(",");
        first = false;
        uint32_t wp = regs ? regs->read(CH_CURR_WP[ch]) : 0;
        uint32_t lost1 = regs ? regs->read(CH_BUF1_LOST[ch]) : 0;
        uint32_t lost2 = regs ? regs->read(CH_BUF2_LOST[ch]) : 0;
        int completed = state.count(ch) ? state.at(ch).completed_chunks : 0;
        std::printf(
            "\"%d\":{\"curr_wp\":%u,\"buf1_lost\":%u,\"buf2_lost\":%u,\"completed_chunks\":%d,"
            "\"chunks_per_channel\":%d}",
            ch, wp, lost1, lost2, completed, chunks_per_channel);
    }
    std::printf("}}\n");
}

// The whole capture: reset, arm, and service the buffers until every channel has its chunks. A template on the
// register-access type so tests can run it against a software model of the DMA (RPTILE2_DAEMON_TEST).
template <class Regs>
int runCapture(Regs* regs, const Args& args) {

    // At least 2 physical address slots are always laid out, even when
    // args.chunks_per_channel is 1 (2026-08-26, single-buffer captures -
    // e.g. live preview, which stopped wanting to fill and then discard a
    // second buffer just to have somewhere for hardware's autonomous
    // buffer1->buffer2 swap to land). This is NOT optional: if
    // dma_dst_addr2 collapsed onto the exact same address as
    // dma_dst_addr1 (which a plain chunk_index % chunks_per_channel would
    // do at chunks_per_channel=1), samples arriving after the swap would
    // be written straight over buffer1's data. So buffer2 always gets its
    // own distinct (and, for a single-buffer request, normally unused -
    // trig_post_samp stops the sample source before any real data reaches
    // it) address. Everything else only cares about
    // args.chunks_per_channel for "how many chunks do we need to see
    // complete": a channel is marked done the moment completed_chunks
    // reaches it, regardless of how many address slots exist.
    const int addr_slots = std::max(args.chunks_per_channel, 2);

    int interrupts_seen = 0;
    std::map<int, ChannelState> state;
    for (int ch : args.channels) state[ch] = ChannelState{};

    try {
        // --- RESET first, then enable exactly the channels we're using
        // (chan_ctrl.en_chN - see file header), THEN program the initial
        // ping-pong pair, THEN arm. Order matters (confirmed the hard way,
        // 2026-08-25 long-acquisition testing): programming dma_dst_addr1/2
        // before CTRL_RESET corrupts the buffers currently sitting in those
        // registers. chan_ctrl.en_chN is NOT reset by CTRL_RESET (unlike
        // the old standalone chan_en register this replaced - chan_ctrl is
        // a plain persisted config register, not part of the DMA
        // controller's own reset domain), so leaving a stale en_chN=1 from
        // an earlier, different-channel-set run is exactly the
        // cross-channel interference case this write guards against -
        // every channel not in --channels must be explicitly cleared here,
        // not just assumed zero. Read-modify-write, not a blind overwrite:
        // chan_ctrl also carries ramp_chN/trig_edge_chN bits board-service's
        // own _configure()/GUI may have already set before this process
        // was spawned - clobbering those would silently undo the caller's
        // own ramp-test/trigger-edge selection.
        //
        // osc_acquire.v's own FSM (IDLE/PRE_SAMP_.../POST_SAMP_...) is
        // completely separate from dma_ctrl's CTRL_RESET below (which only
        // resets rp_dma_s2mm_ctrl.v's DMA-writer FSM) - nothing else was
        // ever forcing it back to IDLE between capture attempts, so it only
        // "naturally" returned to IDLE if the *previous* attempt's
        // POST_SAMP_FILL ran to completion cleanly. Any prior attempt that
        // didn't (a live-preview frame that timed out waiting on the
        // trigger bus, or any other hiccup) left this FSM stranded
        // mid-sequence, and the next arm's ctl_start had no effect on a
        // non-IDLE state (see osc_aquire.v's own IDLE case - it doesn't run
        // at all unless state_cs is already IDLE).
        //
        // STOP alone isn't enough, though - found the hard way via a real
        // simulation testbench (tbn/osc_trigger_chain_tb.sv) after the
        // STOP-only fix still failed to reproduce a clean result: sts_trig_
        // pre_cnt/sts_trig_post_cnt (osc_aquire.v) ONLY reset via ctl_rst,
        // a *different* acq_ctrl bit (RESET, bit 0) that was never written
        // either. Without it, POST_SAMP_FILL's own exit condition
        // (sts_trig_post_cnt == cfg_trig_post_samp-1) can only ever be true
        // on the very first capture after a real ctl_rst (board boot) -
        // every later capture's counter starts already past that value and
        // can never satisfy it again, so POST_SAMP_FILL just runs forever,
        // streaming stale samples indefinitely, until the *next* capture's
        // STOP forcibly interrupts it mid-stream - and that interrupted,
        // contaminated data is exactly what was being reported as each new
        // capture's "first sample". STOP and RESET together, written first
        // before anything else, force both state_cs AND these counters
        // back to a guaranteed-clean slate every single time, regardless
        // of how the previous attempt ended.
        regs->write(REG_ACQ_CTRL, ACQ_STOP | ACQ_RESET);

        regs->write(REG_DMA_CTRL, DMA_CTRL_RESET);
        regs->write(REG_DMA_CTRL, 0);

        uint32_t chan_ctrl = regs->read(REG_CHAN_CTRL);
        chan_ctrl &= ~CHAN_CTRL_EN_MASK;
        for (int ch : args.channels) chan_ctrl |= (1u << ch);
        regs->write(REG_CHAN_CTRL, chan_ctrl);

        for (size_t i = 0; i < args.channels.size(); ++i) {
            int ch = args.channels[i];
            regs->write(CH_DMA_DST_ADDR1[ch],
                        static_cast<uint32_t>(chunkAddr(args, addr_slots, static_cast<int>(i), 0)));
            regs->write(CH_DMA_DST_ADDR2[ch],
                        static_cast<uint32_t>(chunkAddr(args, addr_slots, static_cast<int>(i), 1)));
        }

        // --- Arm (STRT|MODE_NORM -> acq_ctrl.arm, always) and start
        // listening in the same breath - see file header for why this must
        // not be split across a process boundary. acq_ctrl.arm is
        // unconditional: osc_acquire.v's FSM only leaves IDLE on ctl_start,
        // and "armed the instant we're ready to receive data" (not gated on
        // any bus condition) is the whole point - only the *trigger* should
        // ever wait on the shared bus.
        //
        // Triggering itself is bus-based now (no more direct force-bit in
        // this register - see ACQ_ARM's own comment): board-service's own
        // _configure() has already written trig_mask to include bit [7]
        // (this module's own sw_trig bit) whenever immediate_trigger is
        // requested, so pulsing REG_SW_TRIG right after arming reproduces
        // the old "trigger fires the same cycle as arming" behavior through
        // the new bus mechanism. immediate_trigger=false skips this pulse
        // entirely and relies purely on whatever real bus source
        // board-service's own trig_mask selects, same as before. ---
        regs->write(REG_DMA_CTRL, DMA_CTRL_START);
        regs->write(REG_ACQ_CTRL, ACQ_ARM);
        if (args.immediate_trigger) {
            regs->write(REG_SW_TRIG, SW_TRIG_PULSE);
        }

        auto allDone = [&]() {
            for (auto& [ch, s] : state)
                if (!s.done) return false;
            return true;
        };

        // One pass: for every unfinished channel, completes every buffer whose full flag is set (see the
        // file header), then acknowledges. Returns whether anything was found.
        auto serviceBuffers = [&]() {
            bool handled = false;
            for (size_t i = 0; i < args.channels.size(); ++i) {
                const int ch = args.channels[i];
                ChannelState& s = state[ch];
                while (!s.done) {
                    if (!dmaStsBufFull(regs->read(REG_DMA_STS), ch, s.active_slot)) break;
                    handled = true;
                    const int slot = s.active_slot;
                    ++s.completed_chunks;
                    if (s.completed_chunks >= args.chunks_per_channel) s.done = true;
                    uint32_t ack_bits = dmaAckIntr(ch);
                    if (s.next_chunk_idx < args.chunks_per_channel) {
                        // Another chunk goes into this buffer: its address first, THEN the ack that frees it
                        // - hardware never sees "free" while still holding the old address.
                        regs->write(slot == 1 ? CH_DMA_DST_ADDR1[ch] : CH_DMA_DST_ADDR2[ch],
                                    static_cast<uint32_t>(chunkAddr(args, addr_slots, static_cast<int>(i),
                                                                    s.next_chunk_idx)));
                        ++s.next_chunk_idx;
                        ack_bits |= slot == 1 ? dmaAckBuf1(ch) : dmaAckBuf2(ch);
                    }
                    // else: nothing more to capture into this buffer - left unacknowledged on purpose
                    s.active_slot = (slot == 1) ? 2 : 1;
                    // Acknowledged right away, buffer by buffer: the hardware gets its buffer back as early as
                    // possible, and the next flag read must not still see this buffer's flag (with both
                    // buffers full, the loop is back at this slot after one more buffer).
                    regs->write(REG_DMA_ACK, ack_bits);
                }
            }
            return handled;
        };

        auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(args.timeout_ms);
        for (;;) {
            // Repeat until a whole pass finds nothing: a buffer can complete between the flag read and the
            // acknowledge, and that ack also clears its interrupt - only the flag still shows it.
            while (serviceBuffers() && !allDone()) {
            }
            if (allDone()) break;

            int remaining_ms = static_cast<int>(
                std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now())
                    .count());
            if (remaining_ms <= 0) {
                printResultJson(false, "timeout", args.channels, state, args.chunks_per_channel, regs,
                                 interrupts_seen);
                return 1;
            }
            if (regs->waitForInterrupt(remaining_ms)) ++interrupts_seen;
        }

        // Report first (reads buf1/2_lost, curr_wp live off regs - a
        // RESET zeroes those, so it has to happen after this, not before).
        printResultJson(true, nullptr, args.channels, state, args.chunks_per_channel, regs, interrupts_seen);

        // Then stop the hardware immediately, before returning control to
        // board-service for the mmap read (2026-08-26). Acking both
        // buffers leaves the FSM free to keep running - trig_post_samp's
        // own sample counter and the DMA controller's own buffer-full
        // detection are two independently implemented mechanisms with no
        // guarantee of landing on the exact same sample, so there's a
        // real window where the hardware wraps back into a freshly-acked
        // buffer and starts overwriting the very data board-service is
        // about to read, before it ever gets there. Confirmed on
        // hardware: a single-channel, single-pair-of-buffers capture
        // (chunks_per_channel=2, no reprogramming involved at all) showed
        // a real sample-loss discontinuity right at the buffer1/buffer2
        // boundary until this reset was added - see Scope module.md's
        // 2026-08-26 chan_en entry.
        regs->write(REG_DMA_CTRL, DMA_CTRL_RESET);
        regs->write(REG_DMA_CTRL, 0);
        return 0;
    } catch (const std::exception& e) {
        printResultJson(false, e.what(), args.channels, state, args.chunks_per_channel, regs, interrupts_seen);
        return 1;
    }
}

}  // namespace

#ifndef RPTILE2_DAEMON_TEST
int main(int argc, char** argv) {
    Args args = parseArgs(argc, argv);
    UioRegs* regs = nullptr;
    try {
        regs = new UioRegs(OSC_UIO_PATH);
    } catch (const std::exception& e) {
        printResultJson<UioRegs>(false, e.what(), args.channels, std::map<int, ChannelState>{},
                                 args.chunks_per_channel, nullptr, 0);
        return 1;
    }
    const int rc = runCapture(regs, args);
    delete regs;
    return rc;
}
#endif
