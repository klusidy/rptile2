// Runs the capture daemon's runCapture() (new, flag-based) and a copy of the OLD curr_wp-based loop against a
// software model of the DMA ping-pong: buffers with "full" flags that stay set until acknowledged, a level
// interrupt cleared by the interrupt ack, a source that keeps producing 1 sample / 8 ns and drops samples while
// the next buffer is not free, register accesses that cost time, and a wake-up latency.
// Build and run (Linux headers needed - WSL is fine; no hardware involved):
//   g++ -std=c++17 -O1 -g daemon_sim_test.cpp -o /tmp/daemon_sim && /tmp/daemon_sim
// "debug" as the first argument runs one 8 KB / 3 chunk capture and prints channel 0's end state.
#define RPTILE2_DAEMON_TEST
#include "../src/main.cpp"

#include <cmath>
#include <cinttypes>
#include <set>

struct Chan {
    bool enabled = false;
    uint32_t addr_reg[3] = {0, 0, 0};
    int cur = 1;
    int64_t filled = 0;
    bool filling = false;
    bool full[3] = {false, false, false};
    bool intr = false;
    uint32_t lost[3] = {0, 0, 0};
    uint32_t base = 0;
    std::set<uint32_t> written;   // base addresses that have received data in this capture
    int overwrites = 0;           // fills started at an address that already holds data
    int64_t pos = 0;              // samples of the source this channel has seen
    uint64_t lost_total = 0;      // never reset
    int fills_completed = 0;      // buffers the hardware really filled
};

struct FakeRegs {
    double access_ns, wake_ns;
    int64_t spc;                  // samples per chunk
    int64_t budget;               // samples the source will produce (trig_post_samp + 1)
    double now = 0, t0 = 0;
    bool started = false, armed = false, src_on = false;
    uint32_t chan_ctrl = 0;
    Chan ch[4];
    int wakes = 0;

    FakeRegs(double a, double w, int64_t chunk_bytes, int64_t budget_) : access_ns(a), wake_ns(w), spc(chunk_bytes / 2), budget(budget_) {}

    void startFill(Chan& c) {
        c.base = c.addr_reg[c.cur];
        if (c.written.count(c.base)) ++c.overwrites;
        c.written.insert(c.base);
        c.filling = true;
    }
    void process(Chan& c, int64_t target) {
        while (c.pos < target) {
            if (!c.filling) {                       // next buffer not free: the arriving samples are lost
                c.lost[c.cur] += static_cast<uint32_t>(target - c.pos);
                c.lost_total += static_cast<uint64_t>(target - c.pos);
                c.pos = target;
                break;
            }
            int64_t n = std::min(target - c.pos, spc - c.filled);
            c.filled += n;
            c.pos += n;
            if (c.filled == spc) {
                c.full[c.cur] = true;
                ++c.fills_completed;
                c.intr = true;
                c.cur = 3 - c.cur;
                c.filled = 0;
                c.filling = false;
                if (!c.full[c.cur]) startFill(c);
            }
        }
    }
    void advance(double t) {
        if (!src_on) return;
        int64_t target = std::min<int64_t>(budget, static_cast<int64_t>(std::floor((t - t0) / 8.0 + 1e-6)));
        for (auto& c : ch) if (c.enabled) process(c, target);
    }
    uint32_t read(uint32_t off) {
        advance(now);
        now += access_ns;
        if (off == REG_DMA_STS) {
            uint32_t v = 0;
            for (int i = 0; i < 4; ++i)
                v |= ((ch[i].full[1] ? 1u : 0u) | (ch[i].full[2] ? 2u : 0u) | (ch[i].cur == 2 ? 16u : 0u)) << (i * 5);
            return v;
        }
        if (off == REG_CHAN_CTRL) return chan_ctrl;
        for (int i = 0; i < 4; ++i) {
            if (off == CH_CURR_WP[i]) return ch[i].filling ? ch[i].base + static_cast<uint32_t>(ch[i].filled * 2) : ch[i].addr_reg[ch[i].cur];
            if (off == CH_BUF1_LOST[i]) return ch[i].lost[1];
            if (off == CH_BUF2_LOST[i]) return ch[i].lost[2];
        }
        return 0;
    }
    void write(uint32_t off, uint32_t v) {
        advance(now);
        now += access_ns;
        if (off == REG_ACQ_CTRL) {
            if (v & (ACQ_RESET | ACQ_STOP)) { src_on = false; armed = false; }
            if (v & ACQ_ARM) armed = true;
        } else if (off == REG_SW_TRIG) {
            if (armed && started && !src_on) { src_on = true; t0 = now; for (auto& c : ch) c.pos = 0; }
        } else if (off == REG_CHAN_CTRL) {
            chan_ctrl = v;
            for (int i = 0; i < 4; ++i) ch[i].enabled = (v >> i) & 1u;
        } else if (off == REG_DMA_CTRL) {
            if (v & DMA_CTRL_RESET) {
                started = false;
                for (auto& c : ch) { c.full[1] = c.full[2] = false; c.intr = false; c.filling = false; c.filled = 0; c.cur = 1; c.lost[1] = c.lost[2] = 0; }
            }
            if (v & DMA_CTRL_START) {
                started = true;
                for (auto& c : ch) if (c.enabled) { c.cur = 1; c.filled = 0; startFill(c); }
            }
        } else if (off == REG_DMA_ACK) {
            for (int i = 0; i < 4; ++i) {
                Chan& c = ch[i];
                if ((v >> i) & 1u) c.intr = false;
                for (int slot = 1; slot <= 2; ++slot)
                    if ((v >> (slot * 4 + i)) & 1u) {
                        c.full[slot] = false;
                        if (!c.filling && c.cur == slot) startFill(c);   // the DMA was waiting for exactly this buffer
                    }
            }
        } else {
            for (int i = 0; i < 4; ++i) {
                if (off == CH_DMA_DST_ADDR1[i]) ch[i].addr_reg[1] = v;
                if (off == CH_DMA_DST_ADDR2[i]) ch[i].addr_reg[2] = v;
            }
        }
    }
    bool waitForInterrupt(int timeout_ms) {
        advance(now);
        auto anyIntr = [&] { for (auto& c : ch) if (c.enabled && c.intr) return true; return false; };
        if (!anyIntr()) {
            double best = 1e300;
            if (src_on)
                for (auto& c : ch)
                    if (c.enabled && c.filling) {
                        int64_t k = c.pos + (spc - c.filled);
                        if (k <= budget) best = std::min(best, t0 + k * 8.0);
                    }
            double limit = now + timeout_ms * 1e6;
            if (best <= limit) { now = std::max(now, best); advance(now); }
            else { now = limit; return false; }
        }
        now += wake_ns;
        ++wakes;
        return true;
    }
};

// ---- the OLD completion logic (copied from the daemon before the fix): curr_wp past the end of the chunk's range
int runOld(FakeRegs* regs, const Args& args) {
    const int addr_slots = std::max(args.chunks_per_channel, 2);
    struct S { int active_slot = 1; int slot_chunk[3] = {-1, 0, 1}; int next = 2; int completed = 0; bool done = false; };
    std::map<int, S> st;
    for (int c : args.channels) st[c] = S{};
    regs->write(REG_ACQ_CTRL, ACQ_STOP | ACQ_RESET);
    regs->write(REG_DMA_CTRL, DMA_CTRL_RESET);
    regs->write(REG_DMA_CTRL, 0);
    uint32_t cc = regs->read(REG_CHAN_CTRL) & ~CHAN_CTRL_EN_MASK;
    for (int c : args.channels) cc |= 1u << c;
    regs->write(REG_CHAN_CTRL, cc);
    for (size_t i = 0; i < args.channels.size(); ++i) {
        int c = args.channels[i];
        regs->write(CH_DMA_DST_ADDR1[c], static_cast<uint32_t>(chunkAddr(args, addr_slots, (int)i, 0)));
        regs->write(CH_DMA_DST_ADDR2[c], static_cast<uint32_t>(chunkAddr(args, addr_slots, (int)i, 1)));
    }
    regs->write(REG_DMA_CTRL, DMA_CTRL_START);
    regs->write(REG_ACQ_CTRL, ACQ_ARM);
    regs->write(REG_SW_TRIG, SW_TRIG_PULSE);
    auto allDone = [&] { for (auto& [c, s] : st) if (!s.done) return false; return true; };
    auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(args.timeout_ms);
    while (!allDone()) {
        if (std::chrono::steady_clock::now() >= deadline) return 1;
        if (!regs->waitForInterrupt(args.timeout_ms)) continue;
        uint32_t ack = 0;
        for (size_t i = 0; i < args.channels.size(); ++i) {
            int c = args.channels[i];
            S& s = st[c];
            if (s.done) continue;
            uint32_t wp = regs->read(CH_CURR_WP[c]);
            uint64_t lo = chunkAddr(args, addr_slots, (int)i, s.slot_chunk[s.active_slot]);
            if (wp < lo + args.chunk_bytes) continue;
            int slot = s.active_slot;
            if (++s.completed >= args.chunks_per_channel) s.done = true;
            if (s.next < addr_slots) {
                regs->write(slot == 1 ? CH_DMA_DST_ADDR1[c] : CH_DMA_DST_ADDR2[c], static_cast<uint32_t>(chunkAddr(args, addr_slots, (int)i, s.next)));
                s.slot_chunk[slot] = s.next++;
            }
            s.active_slot = slot == 1 ? 2 : 1;
            ack |= dmaAckIntr(c) | (slot == 1 ? dmaAckBuf1(c) : dmaAckBuf2(c));
        }
        if (ack) regs->write(REG_DMA_ACK, ack);
    }
    return 0;
}

struct Result { int rc; int wakes; int overwrites; uint64_t lost_max; bool false_ok; };

template <class Fn>
Result runWith(Fn&& fn, int64_t chunk_bytes, int n, int margin, double access_ns, double wake_ns) {
    Args a;
    a.channels = {0, 1, 2, 3};
    a.base_addr = 0x2000000;
    a.chunk_bytes = static_cast<uint64_t>(chunk_bytes);
    a.chunks_per_channel = n;
    a.timeout_ms = 30;                       // real time: only spent on failures
    FakeRegs regs(access_ns, wake_ns, chunk_bytes, (int64_t)n * (chunk_bytes / 2) + margin);
    std::fflush(stdout);
    int saved = dup(1), dn = open("/dev/null", O_WRONLY);
    dup2(dn, 1);
    int rc = fn(&regs, a);
    std::fflush(stdout);
    dup2(saved, 1); close(saved); close(dn);
    Result r{rc, regs.wakes, 0, 0, false};
    for (auto& c : regs.ch) {
        r.overwrites += c.overwrites;
        r.lost_max = std::max(r.lost_max, c.lost_total);
        if (rc == 0 && c.fills_completed < n) r.false_ok = true;   // reported success without the data
    }
    return r;
}

int main(int argc, char** argv) {
    if (argc > 1 && std::string(argv[1]) == "debug") {      // one run with a timeline of channel 0
        Args a; a.channels = {0, 1, 2, 3}; a.base_addr = 0x2000000; a.chunk_bytes = 8192; a.chunks_per_channel = 3; a.timeout_ms = 30;
        FakeRegs regs(1000, 30000, 8192, 3 * 4096 + 256);
        int rc = runCapture(&regs, a);
        const Chan& c = regs.ch[0];
        std::printf("rc=%d wakes=%d now=%.0f ns | ch0: pos=%lld filled=%lld filling=%d cur=%d full1=%d full2=%d lost1=%u lost2=%u lost_total=%llu written=%zu\n",
                    rc, regs.wakes, regs.now, (long long)c.pos, (long long)c.filled, c.filling, c.cur, c.full[1], c.full[2], c.lost[1], c.lost[2], (unsigned long long)c.lost_total, c.written.size());
        return 0;
    }
    const int sizes[] = {8192, 65536, 262144};
    const int ns[] = {1, 2, 3, 6};
    int failures = 0;

    std::printf("== OLD logic on the model (should fail like the hardware did: N>=2 times out, thousands of wakes)\n");
    for (int sz : sizes)
        for (int n : ns) {
            Result r = runWith([](FakeRegs* g, const Args& a) { return runOld(g, a); }, sz, n, 256, 1000, 30000);
            std::printf("  chunk %7d  N=%d : %-7s wakes=%d\n", sz, n, r.rc == 0 ? "ok" : "TIMEOUT", r.wakes);
        }

    for (int margin : {256, 0}) {
        std::printf("== NEW logic, trig_post_samp margin %d  (register access 1 us, wake-up latency 30 us)\n", margin);
        for (int sz : sizes)
            for (int n : ns) {
                Result r = runWith([](FakeRegs* g, const Args& a) { return runCapture(g, a); }, sz, n, margin, 1000, 30000);
                bool good = r.rc == 0 && !r.false_ok && r.overwrites == 0 && r.lost_max <= static_cast<uint64_t>(margin);
                std::printf("  chunk %7d  N=%d : %-7s wakes=%-3d overwrites=%d lost(max/channel)=%" PRIu64 "%s\n", sz, n,
                            r.false_ok ? "FALSE-OK" : r.rc == 0 ? "ok" : "TIMEOUT", r.wakes, r.overwrites, r.lost_max,
                            good ? "" : (sz >= 65536 ? "   <-- FAIL" : "   (expected: too small)"));
                if (!good && sz >= 65536) ++failures;
                if (sz == 8192 && n == 1 && !good) ++failures;
            }
    }
    // a slow daemon (50 us per register access, 200 us wake-up) still copes with big chunks
    std::printf("== NEW logic, slow system (50 us per access, 200 us wake-up), margin 256\n");
    for (int n : ns) {
        Result r = runWith([](FakeRegs* g, const Args& a) { return runCapture(g, a); }, 262144, n, 256, 50000, 200000);
        bool good = r.rc == 0 && !r.false_ok && r.overwrites == 0 && r.lost_max <= 256;
        std::printf("  chunk  262144  N=%d : %-7s wakes=%-3d overwrites=%d lost=%" PRIu64 "%s\n", n, r.rc == 0 ? "ok" : "TIMEOUT", r.wakes, r.overwrites, r.lost_max, good ? "" : "   <-- FAIL");
        if (!good) ++failures;
    }
    std::printf(failures ? "FAILED (%d)\n" : "ALL OK\n", failures);
    return failures ? 1 : 0;
}
