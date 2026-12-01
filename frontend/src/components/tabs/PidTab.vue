<!--
  PID "level 4": the controller as a signal-flow diagram (same style as the IQD and damper tabs), the
  frequency response of what it is set to, and the relay auto-tuning. Backed by board-service/modules/pid.py
  (settings in physical units: gain ratio, the integrator's unity-gain frequency, the D time in ns).

  Diagram: setpoint (constant or stream) minus the signal gives the error, which passes the single-pole
  error filter (bypassable), fans out to P, I and D and is summed (D can be left out), then the output stage
  clamps it to 16 bits and freezes it while the signal is outside the gate range. Relay mode replaces
  the whole chain by +-A with the sign of the error. The faded paths are the ones not in use.

  Frequency response: what the controller does to a sine of a given frequency, magnitude and phase, with the
  controller's own pipeline delay (7 clocks, 56 ns) and an extra delay you enter for the rest of the loop
  (ADC, DAC, cables, the plant's dead time), see src/dsp/pidResponse.js.

  Relay tuning (Astrom-Haegglund): the relay drives the process, the loop oscillates, and amplitude and period of
  that oscillation give the ultimate gain and period, from which classic rules compute the three gains. The
  oscillation is read from the scope and typed in here.
-->
<template>
  <div class="pid-tab">
    <!-- header: the state in a sentence, warnings first -->
    <q-card flat bordered class="q-mb-sm">
      <q-card-section class="row items-center no-wrap q-gutter-x-md q-py-sm">
        <div class="col text-caption ellipsis headline" :class="headline.cls">
          {{ headline.text }}
          <q-tooltip max-width="480px" anchor="bottom left" self="top left">
            <div v-if="error">{{ error }}</div>
            <div v-for="w in warnings" :key="w.long">⚠ {{ w.long }}</div>
            <div>{{ summary }}</div>
          </q-tooltip>
        </div>
        <q-btn label="Refresh" icon="refresh" dense flat no-caps @click="refreshConfig()" />
      </q-card-section>
    </q-card>

    <div ref="host" class="canvas-host">
      <div class="canvas-sizer" :style="{ width: DW * scale + 'px', height: DH * scale + 'px' }">
        <div class="canvas" :style="{ width: DW + 'px', height: DH + 'px', transform: `scale(${scale})` }">
          <div class="box" :style="{ left: BOX_LEFT + 'px', width: BOX_RIGHT - BOX_LEFT + 'px', top: BOX_TOP + 'px', height: BOX_BOTTOM - BOX_TOP + 'px' }" />

          <div v-for="g in GROUPS" :key="g.id" class="group" :style="{ left: g.x + 'px', top: g.y + 'px', width: g.w + 'px', height: g.h + 'px' }">
            <div class="group-title">{{ g.title }}</div>
            <q-tooltip v-if="g.tip" max-width="340px" :delay="400" anchor="top middle" self="bottom middle">{{ g.tip }}</q-tooltip>
          </div>

          <svg class="arrows" :width="DW" :height="DH" :viewBox="`0 0 ${DW} ${DH}`">
            <defs>
              <marker id="pid-head" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M1.5 1.5 L8.5 5 L1.5 8.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
              </marker>
            </defs>
            <g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path v-for="a in arrowsSorted" :key="a.id" :d="a.d" :class="{ inactive: a.off, dashed: a.dashed }" :marker-end="a.join ? null : 'url(#pid-head)'" />
            </g>
            <circle v-for="(j, i) in JUNCTIONS" :key="'j' + i" :cx="j[0]" :cy="j[1]" r="3.2" fill="currentColor" stroke="none" />
            <!-- the summing point -->
            <g :class="{ inactive: relayOn }">
              <circle :cx="SUM.x" :cy="SUM.y" :r="SUM.r" fill="#232b38" stroke="rgba(255,255,255,0.85)" stroke-width="2" />
              <text :x="SUM.x" :y="SUM.y + 7" text-anchor="middle" font-size="22" font-family="'Times New Roman', serif" fill="currentColor">Σ</text>
            </g>
          </svg>

          <div
            v-for="n in NODES" :key="n.id" class="node" :class="n.kind"
            :style="{ left: n.x - NODE_W / 2 + 'px', top: n.y - NODE_H / 2 + 'px', width: NODE_W + 'px', height: NODE_H + 'px' }"
          >
            <svg :width="NODE_W" :height="NODE_H" :viewBox="`0 0 ${NODE_W} ${NODE_H}`">
              <polygon :points="`${NODE_W / 2},2 ${NODE_W - 2},${NODE_H / 2} ${NODE_W / 2},${NODE_H - 2} 2,${NODE_H / 2}`" />
            </svg>
            <span v-html="n.html" />
            <q-tooltip max-width="320px" anchor="top middle" self="bottom middle">{{ n.tip }}</q-tooltip>
          </div>

          <div v-for="c in CARDS" :key="c.id + '-t'" class="card-title" :class="{ inactive: cardOff(c) }"
               :style="{ left: c.x + 4 + 'px', top: c.y - 20 + 'px' }">{{ c.title }}</div>
          <div class="caption" :style="pos(PADS[0].x + 2, 62)">setpoint</div>
          <div class="caption relay" :class="{ inactive: !relayOn }" :style="pos(640, 41)">relay mode: ±A · sign(e), P, I and D are bypassed</div>

          <div
            v-for="c in CARDS" :key="c.id" class="calc" :class="{ inactive: cardOff(c) }"
            :style="{ left: c.x + 'px', top: c.y + 'px', width: c.w + 'px', height: c.h + 'px' }"
          >
            <div v-for="(l, i) in c.lines" :key="i" class="eq" v-html="l" />
            <q-tooltip max-width="400px" :delay="400" anchor="bottom middle" self="top middle">
              <div class="tip-title">{{ c.title }}</div>
              <div v-for="(p, i) in c.tip" :key="i" class="tip-par" v-html="p" />
            </q-tooltip>
          </div>

          <!-- setpoint selector -->
          <div
            v-for="p in PADS" :key="p.id" class="pad" :class="{ on: padOn(p) }"
            :style="{ left: p.x + 'px', top: p.y - PAD_H / 2 + 'px', width: p.w + 'px', height: PAD_H + 'px' }"
            @click="pickPad(p)"
          >
            {{ p.label }}
            <q-tooltip max-width="340px" anchor="top middle" self="bottom middle"><span v-html="p.tip" /></q-tooltip>
          </div>

          <!-- ============== settings, each next to its block ============== -->
          <div class="field" :class="{ inactive: form.spMode === 'stream' }" :style="pos(PADS[0].x, 192, 104)">
            <q-input v-model.number="form.spValue" type="number" step="0.01" dense outlined label="value" hide-bottom-space
                     :class="{ edited: dirty.spValue }" @update:model-value="dirty.spValue = true" @blur="send('spValue')" @keyup.enter="send('spValue')">
              <q-tooltip max-width="340px">The constant setpoint, a fraction of full scale (1 = about 1 V at the ADC). It is also the value the relay oscillates around.</q-tooltip>
            </q-input>
          </div>

          <!-- error filter -->
          <div class="field switch" :style="pos(404, 176)">
            <q-toggle :model-value="filter.bypass" dense size="sm" label="bypass" @update:model-value="(v) => setNow('/api/pid/filter', { bypass: v })">
              <q-tooltip max-width="340px">Feed the raw error to P, I and D. One clock less latency, and the controller sees the noise at full bandwidth.</q-tooltip>
            </q-toggle>
          </div>
          <div class="field" :class="{ inactive: filter.bypass }" :style="pos(404, 212, 150)">
            <q-input v-model.number="form.filterHz" type="number" dense outlined label="corner" suffix="Hz" hide-bottom-space
                     :class="{ edited: dirty.filterHz }" @update:model-value="dirty.filterHz = true" @blur="send('filterHz')" @keyup.enter="send('filterHz')">
              <q-tooltip max-width="360px">
                Corner frequency of the single-pole low-pass on the error, a = 1 − exp(−2π f / fs) in a 16-bit coefficient
                (a = {{ round(filter.pole, 5) }} now). It adds lag in front of all three terms. 0 closes it: the controller then sees nothing.
              </q-tooltip>
            </q-input>
          </div>

          <!-- gains -->
          <div class="field" :class="{ inactive: relayOn }" :style="pos(TERM_FIELD_X, 118, 132)">
            <q-input v-model.number="form.kp" type="number" step="0.05" dense outlined label="K p" hide-bottom-space
                     :class="{ edited: dirty.kp }" @update:model-value="dirty.kp = true" @blur="send('kp')" @keyup.enter="send('kp')">
              <q-tooltip max-width="360px">Proportional gain, a ratio (1 = unity). One register step is 2⁻¹⁴, the range about ±8. Now {{ gains.kp_raw }} in the register.</q-tooltip>
            </q-input>
          </div>
          <div class="field" :class="{ inactive: relayOn }" :style="pos(TERM_FIELD_X, 218, 132)">
            <q-input v-model.number="form.kiHz" type="number" dense outlined label="f I" suffix="Hz" hide-bottom-space
                     :class="{ edited: dirty.kiHz }" @update:model-value="dirty.kiHz = true" @blur="send('kiHz')" @keyup.enter="send('kiHz')">
              <q-tooltip max-width="360px">
                Integral gain as the frequency at which the integrator path alone has unity gain (Ki = 2π f). One register step is
                {{ round(kiStepHz, 0) }} Hz, so a slower integrator than that is not possible. Now {{ gains.ki_raw }} in the register.
              </q-tooltip>
            </q-input>
          </div>
          <div class="field" :class="{ inactive: relayOn || modeCfg.pi_only }" :style="pos(TERM_FIELD_X, 348, 132)">
            <q-input v-model.number="form.kdNs" type="number" dense outlined label="T D" suffix="ns" hide-bottom-space
                     :class="{ edited: dirty.kdNs }" @update:model-value="dirty.kdNs = true" @blur="send('kdNs')" @keyup.enter="send('kdNs')">
              <q-tooltip max-width="360px">
                Derivative gain as a time: the D path is T<sub>D</sub> · s. One register step is {{ round(kdStepNs, 4) }} ns (0.49 ps), the range about 64 ns, so the
                derivative only matters in the MHz range. Now {{ gains.kd_raw }} in the register.
              </q-tooltip>
            </q-input>
          </div>
          <div class="field switch" :style="pos(612, 408)">
            <q-toggle :model-value="!modeCfg.pi_only" dense size="sm" label="D in the output" @update:model-value="(v) => setNow('/api/pid/mode', { pi_only: !v })">
              <q-tooltip max-width="340px">Off: out₀ carries P+I only (one clock less latency); D is left out.</q-tooltip>
            </q-toggle>
          </div>
          <div class="live" :style="pos(612, 280)">integrator <b>{{ status.accumulator }}</b>
            <q-tooltip max-width="320px">The upper 16 bits of the 48-bit integrator, in output counts (full scale 32768).</q-tooltip>
          </div>
          <div class="field" :style="pos(TERM_FIELD_X, 274)">
            <q-btn label="Reset" icon="restart_alt" dense flat no-caps size="sm" class="outlined" @click="post('/api/pid/reset-accumulator')">
              <q-tooltip max-width="320px">Clears the integrator at once.</q-tooltip>
            </q-btn>
          </div>

          <!-- gate and output -->
          <div class="field" :style="pos(GATE.x + 14, GATE.y + 38, 84)">
            <q-input v-model.number="form.gateLow" type="number" step="0.05" dense outlined label="low" hide-bottom-space
                     :class="{ edited: dirty.gateLow }" @update:model-value="dirty.gateLow = true" @blur="send('gateLow')" @keyup.enter="send('gateLow')">
              <q-tooltip max-width="340px">Lower bound of the valid range of the signal (fraction of full scale). Below it the output freezes.</q-tooltip>
            </q-input>
          </div>
          <div class="field" :style="pos(GATE.x + 106, GATE.y + 38, 84)">
            <q-input v-model.number="form.gateHigh" type="number" step="0.05" dense outlined label="high" hide-bottom-space
                     :class="{ edited: dirty.gateHigh }" @update:model-value="dirty.gateHigh = true" @blur="send('gateHigh')" @keyup.enter="send('gateHigh')">
              <q-tooltip max-width="340px">Upper bound of the valid range of the signal (fraction of full scale). Above it the output freezes.</q-tooltip>
            </q-input>
          </div>
          <div class="field" :style="pos(GATE.x + 198, GATE.y + 38, 78)">
            <q-input v-model.number="form.gateDecay" type="number" step="0.00001" dense outlined label="decay" hide-bottom-space
                     :class="{ edited: dirty.gateDecay }" @update:model-value="dirty.gateDecay = true" @blur="send('gateDecay')" @keyup.enter="send('gateDecay')">
              <q-tooltip max-width="360px">While gated the integrator is multiplied by this every clock: 0 clears it at once. Even the largest value (65535/65536) forgets with a time constant of about 0.5 ms; now {{ decayTau }}.</q-tooltip>
            </q-input>
          </div>
          <div v-for="(c, i) in CHIPS" :key="c.key" class="chip" :class="{ on: status[c.key], warn: c.warn && status[c.key] }" :style="pos(GATE.x + 14 + i * 84, GATE.y + 88)">
            {{ c.label }}<q-tooltip max-width="300px">{{ c.tip }}</q-tooltip>
          </div>

          <!-- out1 -->
          <div class="field" :style="pos(1090, 440, 150)">
            <q-select :model-value="modeCfg.debug" :options="DEBUG_OPTIONS" dense outlined label="out₁ carries" hide-bottom-space
                      @update:model-value="(v) => setNow('/api/pid/mode', { debug: v })">
              <q-tooltip max-width="360px">What the second output stream shows: the error, the flags, or one of three 16-bit slices of the integrator. out₀ is always the control signal.</q-tooltip>
            </q-select>
          </div>
        </div>
      </div>
    </div>

    <!-- ============== frequency response ============== -->
    <q-card flat bordered class="q-mt-md">
      <q-card-section>
        <div class="row items-center q-gutter-x-md">
          <div class="text-subtitle1">Frequency response of the controller</div>
          <q-space />
          <q-input v-model.number="extraDelayNs" type="number" dense outlined label="extra delay" suffix="ns" style="width: 150px" hide-bottom-space>
            <q-tooltip max-width="380px">
              Delay in the loop that is not in the controller: the ADC and DAC pipelines, cables, the plant's dead time. It only
              adds phase lag, 360° · f · delay. Measure it with a loopback (OUT to IN, step on the scope) or leave it 0 for the controller alone.
            </q-tooltip>
          </q-input>
          <q-checkbox v-model="withLatency" dense label="controller pipeline">
            <q-tooltip max-width="360px">Include the controller's own latency: {{ latencyCycles }} clocks = {{ round(latencyCycles * 1e9 / clkHz, 1) }} ns from the signal input to out₀ with the current settings (the filter and D each cost one clock).</q-tooltip>
          </q-checkbox>
        </div>
        <div class="text-caption text-grey q-mt-xs">{{ responseNote }}</div>
        <PlotlyChart class="response-plot" :data="plotData" :layout="plotLayout" />
        <div class="row q-gutter-x-lg text-caption q-mt-sm">
          <div v-for="s in responseStats" :key="s.label"><span class="text-grey">{{ s.label }}</span> <b>{{ s.value }}</b></div>
        </div>
      </q-card-section>
    </q-card>

    <!-- ============== relay tuning ============== -->
    <q-card flat bordered class="q-mt-md">
      <q-card-section>
        <div class="row items-center q-gutter-x-md">
          <div class="text-subtitle1">Relay tuning (Åström–Hägglund)</div>
          <q-space />
          <q-input v-model.number="form.relayPct" type="number" step="1" min="0" max="100" dense outlined label="relay amplitude" suffix="% FS" style="width: 170px" hide-bottom-space
                   :class="{ edited: dirty.relayPct }" @update:model-value="dirty.relayPct = true" @blur="send('relayPct')" @keyup.enter="send('relayPct')">
            <q-tooltip max-width="360px">The relay drives the process with +A and −A, depending on whether the signal is below or above the setpoint. Take it small enough that the process stays in its linear range.</q-tooltip>
          </q-input>
          <q-btn :label="relayOn ? 'Stop relay' : 'Start relay'" :color="relayOn ? 'negative' : 'primary'" no-caps dense class="q-px-md" @click="toggleRelay">
            <q-tooltip max-width="340px">Switches the output from the controller to the relay and back. P, I and D are bypassed meanwhile.</q-tooltip>
          </q-btn>
        </div>
        <ol class="text-caption text-grey q-mt-sm q-pl-md">
          <li>Close the loop in the Router (signal into this controller, control out to the process) and send the signal to the scope. Set the setpoint to the operating point.</li>
          <li><b>Start relay</b>: the signal now oscillates around the setpoint.</li>
          <li>Read the oscillation on the scope: its amplitude (peak, middle to top) and its period. Enter both below.</li>
          <li>Pick a rule and <b>Apply</b>; check the response in the plot above and on the scope. <b>Stop relay</b> first, or apply while it runs, the controller takes over when the relay is off.</li>
        </ol>
        <div class="row q-gutter-md items-start">
          <q-input v-model.number="tune.ampPct" type="number" step="0.1" min="0" dense outlined label="oscillation amplitude" suffix="% FS" style="width: 200px" hide-bottom-space>
            <q-tooltip max-width="340px">Peak amplitude of the signal's oscillation around the setpoint (half of peak to peak), as a percentage of full scale.</q-tooltip>
          </q-input>
          <q-input v-model.number="tune.periodUs" type="number" step="1" min="0" dense outlined label="oscillation period" suffix="µs" style="width: 200px" hide-bottom-space>
            <q-tooltip max-width="340px">Period of the oscillation. Frequency {{ tuneFreqText }}.</q-tooltip>
          </q-input>
          <div v-if="ultimate" class="text-body2 q-mt-xs">
            ultimate gain K<sub>u</sub> = 4A / (π a) = <b>{{ round(ultimate.ku, 3) }}</b>,
            period T<sub>u</sub> = <b>{{ round(tune.periodUs, 3) }} µs</b>
          </div>
        </div>
        <q-markup-table v-if="ultimate" dense flat bordered class="q-mt-md rules" separator="cell">
          <thead>
            <tr><th class="text-left">rule</th><th>K p</th><th>f I</th><th>T D</th><th class="text-left">remarks</th><th /></tr>
          </thead>
          <tbody>
            <tr v-for="r in rules" :key="r.id" :class="{ bad: !r.ok }">
              <td class="text-left">{{ r.name }}</td>
              <td>{{ round(r.kp, 3) }}</td>
              <td>{{ r.kiHz ? fmtHz(r.kiHz) : '–' }}</td>
              <td>{{ r.kdNs ? round(r.kdNs, 2) + ' ns' : '–' }}</td>
              <td class="text-left text-caption">{{ r.remark }}</td>
              <td><q-btn label="Apply" dense flat no-caps size="sm" class="outlined" :disable="r.blocked" @click="applyRule(r)" /></td>
            </tr>
          </tbody>
        </q-markup-table>
      </q-card-section>
    </q-card>
  </div>
</template>

<script setup>
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, reactive, ref, watch } from "vue";
import { Notify } from "quasar";
import { api } from "../../api";
import PlotlyChart from "../PlotlyChart.vue";
import {
  CLK_HZ, controllerResponse, logSpace, crossings, kiHzOfRaw, kdNsOfRaw, ultimateGain, TUNING_RULES, ruleGains, gainLimits,
} from "../../dsp/pidResponse";

// ---- drawing: design space and geometry ------------------------------------------------------
const DW = 1340;
const BOX_LEFT = 40;
const BOX_RIGHT = 1300;
const BOX_TOP = 31;
const BOX_BOTTOM = 500;
const DH = BOX_BOTTOM + 31;
const NODE_W = 76;
const NODE_H = 54;
const PAD_H = 26;
const pos = (x, y, w) => ({ left: x + "px", top: y + "px", ...(w ? { width: w + "px" } : {}) });

const TERM_FIELD_X = 770;
const SUM = { x: 950, y: 235, r: 18 };
const GATE = { x: 980, y: 300, w: 290, h: 124 };

const NODES = [
  { id: "r", x: BOX_LEFT, y: 104, kind: "in", html: "r",
    tip: "Setpoint stream (input 1): used when the setpoint is set to stream. Route any signal here in the Router tab." },
  { id: "y", x: BOX_LEFT, y: 300, kind: "in", html: "y",
    tip: "The regulated signal (input 0): the process variable, as a fraction of full scale." },
  { id: "u", x: BOX_RIGHT, y: 235, kind: "out", html: "u",
    tip: "The control signal (out₀): PID output, or ±A in relay mode. Route it to a DAC or the process in the Router tab." },
  { id: "d", x: BOX_RIGHT, y: 458, kind: "out", html: "dbg",
    tip: "Second output stream (out₁): the error, the flags or a slice of the integrator, as chosen next to it." },
];

const GROUPS = [
  { id: "gate", ...GATE, title: "gate: the output freezes outside the range",
    tip: "While the signal is outside [low, high] the output is held and the integrator decays (or is held, with decay close to 1). Reset values are 0 and 0: open the range before using the controller." },
];

const CARDS = [
  { id: "err", title: "error", x: 250, y: 105, w: 112, h: 60, lines: ["e = r − y"],
    tip: ["Setpoint minus signal, 17 bits. A positive gain therefore pushes the signal up towards the setpoint."] },
  { id: "filter", title: "error filter", x: 400, y: 105, w: 172, h: 60, lines: ["e<sub>f</sub> ← e<sub>f</sub> + a (e − e<sub>f</sub>)"],
    tip: ["A single-pole low-pass on the error, kept with 16 extra fractional bits. It runs even while the output is gated.",
          "Bypassed it costs one clock less latency."] },
  { id: "p", title: "proportional", x: 600, y: 100, w: 310, h: 70, lines: ["P = K<sub>p</sub> · e<sub>f</sub>"],
    tip: ["Kp = kp / 2¹⁴: the register value 16384 is a gain of exactly 1."] },
  { id: "i", title: "integral", x: 600, y: 200, w: 310, h: 70, lines: ["I = K<sub>i</sub> Σ e<sub>f</sub>"],
    tip: ["The integrator accumulates K<sub>i</sub> e<sub>f</sub> every clock in a 48-bit accumulator, so K<sub>i</sub> is per sample: ki / 2¹⁴. In continuous time the path has unity gain at f<sub>I</sub> = K<sub>i</sub> fs / 2π.",
          "It stops accumulating while the output is clamped in the direction of the error (anti-windup), and it decays or holds while the signal is outside the gate range."] },
  { id: "d", title: "derivative", x: 600, y: 330, w: 310, h: 70, lines: ["D = K<sub>d</sub> (e<sub>f</sub> − e<sub>f</sub>′)"],
    tip: ["The difference of two successive filtered errors times kd / 2¹⁴. In continuous time this is T<sub>D</sub> · s with T<sub>D</sub> = K<sub>d</sub> / fs, at most about 64 ns.",
          "The D term is the last DSP of the chain; leaving it out of the output saves a clock."] },
  { id: "out", title: "output", x: 990, y: 195, w: 170, h: 80, lines: ["u = clamp(Σ)", "frozen while gated"],
    tip: ["The sum windowed to 16 bits and clamped at full scale. A clamp sets the saturated flag and stops the integrator from winding up further.",
          "While the signal is outside the gate range the output is held at its last value."] },
];

const PADS = [
  { id: "sp-stream", x: 110, y: 104, w: 70, label: "stream", value: "stream",
    tip: "The setpoint is the signal routed to the setpoint input (r)." },
  { id: "sp-const", x: 110, y: 166, w: 70, label: "const", value: "const",
    tip: "The setpoint is the constant below (and the relay oscillates around it)." },
];

// the arrows (`join`: ends in a junction, no head; `off`: when faded)
const ARROWS = [
  { id: "r-pad", d: "M78 104 L108 104", sp: "stream" },
  { id: "pad-stream", d: "M180 104 L192 104 L192 135", join: true, sp: "stream" },
  { id: "pad-const", d: "M180 166 L192 166 L192 135", join: true, sp: "const" },
  { id: "sp-err", d: "M192 135 L248 135" },
  { id: "y-err", d: "M78 300 L305 300 L305 167" },
  { id: "err-filter", d: "M362 135 L398 135", filt: true },
  { id: "filter-bus", d: "M574 135 L586 135", join: true, filt: true },
  { id: "bypass", d: "M380 135 L380 76 L586 76 L586 135", join: true, bypass: true },
  { id: "bus", d: "M586 135 L586 365", join: true, pid: true },
  { id: "bus-p", d: "M586 135 L598 135", pid: true },
  { id: "bus-i", d: "M586 235 L598 235", pid: true },
  { id: "bus-d", d: "M586 365 L598 365", pid: true, dterm: true },
  { id: "p-sum", d: `M912 135 L${SUM.x} 135 L${SUM.x} ${SUM.y - SUM.r - 2}`, pid: true },
  { id: "i-sum", d: `M912 235 L${SUM.x - SUM.r - 2} 235`, pid: true },
  { id: "d-sum", d: `M912 365 L${SUM.x} 365 L${SUM.x} ${SUM.y + SUM.r + 2}`, pid: true, dterm: true },
  { id: "sum-out", d: `M${SUM.x + SUM.r + 2} 235 L988 235`, pid: true },
  { id: "out-u", d: "M1162 235 L1262 235" },
  { id: "relay", d: "M305 105 L305 64 L1075 64 L1075 193", relay: true, dashed: true },
  { id: "gate-out", d: `M1010 ${GATE.y - 2} L1010 277`, dashed: true },
  { id: "dbg", d: "M1242 458 L1262 458" },
];
const JUNCTIONS = [[192, 135], [380, 135], [586, 135], [586, 235], [586, 365]];

const CHIPS = [
  { key: "gated", label: "gated", tip: "The signal is outside [low, high] right now: the output is frozen." },
  { key: "saturated", label: "saturated", tip: "The output is clamped at full scale (the integrator stops winding up).", warn: true },
  { key: "relay_active", label: "relay", tip: "Relay mode is on: P, I and D are bypassed." },
];
const DEBUG_OPTIONS = ["error", "flag", "accum_upper", "accum_mid", "accum_lower"];

// ---- state --------------------------------------------------------------------------------------
const gains = reactive({ kp: 0, ki_hz: 0, kd_ns: 0, kp_raw: 0, ki_raw: 0, kd_raw: 0 });
const filter = reactive({ bypass: false, cutoff_hz: 0, pole: 0 });
const modeCfg = reactive({ pi_only: false, debug: "error" });
const status = reactive({ gated: false, saturated: false, relay_active: false, accumulator: 0 });
const latencyCycles = ref(7);
const clkHz = ref(CLK_HZ);
const relayOn = ref(false);
const form = reactive({ spMode: "const", spValue: 0, filterHz: 0, kp: 0, kiHz: 0, kdNs: 0, gateLow: 0, gateHigh: 0, gateDecay: 0, relayPct: 0 });
const dirty = reactive({});
const error = ref("");
const gateRange = reactive({ low: 0, high: 0 });

const round = (v, d = 6) => (Number.isFinite(v) ? Math.round(v * 10 ** d) / 10 ** d : v);
const sig = (v, n = 4) => (Number.isFinite(v) ? Number(v.toPrecision(n)) : v);
const fmtHz = (hz) => (hz >= 1e6 ? `${round(hz / 1e6, 3)} MHz` : hz >= 1e3 ? `${round(hz / 1e3, 3)} kHz` : `${round(hz, 2)} Hz`);
const decayTau = computed(() => {
  const d = Number(form.gateDecay);
  if (!(d > 0)) return "an immediate clear";
  if (d >= 1) return "no decay";
  return `a time constant of ${fmtUsText(-1 / Math.log(d) / clkHz.value * 1e6)}`;
});
const fmtUsText = (us) => (us >= 1000 ? `${round(us / 1000, 3)} ms` : `${round(us, 3)} µs`);
const kiStepHz = computed(() => kiHzOfRaw(1, clkHz.value));
const kdStepNs = computed(() => kdNsOfRaw(1, clkHz.value));

function put(key, value, force) {
  if (force || !dirty[key]) {
    form[key] = value;
    dirty[key] = false;
  }
}
function takeConfig(c, force = false) {
  Object.assign(gains, c.gains);
  Object.assign(filter, c.filter);
  Object.assign(modeCfg, c.mode);
  Object.assign(status, c.status);
  latencyCycles.value = c.latency_cycles;
  clkHz.value = c.clk_hz;
  relayOn.value = !!c.relay.enable;
  gateRange.low = c.gate.low;
  gateRange.high = c.gate.high;
  form.spMode = c.setpoint.mode;
  put("spValue", round(c.setpoint.value, 5), force);
  put("filterHz", sig(c.filter.cutoff_hz), force);
  put("kp", round(c.gains.kp, 5), force);
  put("kiHz", sig(c.gains.ki_hz), force);
  put("kdNs", sig(c.gains.kd_ns), force);
  put("gateLow", round(c.gate.low, 5), force);
  put("gateHigh", round(c.gate.high, 5), force);
  put("gateDecay", round(c.gate.decay, 6), force);
  put("relayPct", round(c.relay.amplitude * 100, 3), force);
}

function fail(message) {
  error.value = message;
  Notify.create({ type: "negative", message, timeout: 6000, position: "top" });
}
async function refreshConfig(keepError = false) {
  try {
    takeConfig(await api.get("/api/pid/config"), keepError);
    if (!keepError) error.value = "";
  } catch (e) {
    fail(e.message);
  }
}
async function poll() {
  try {
    takeConfig(await api.get("/api/pid/config"));
    if (error.value.startsWith("status:")) error.value = "";
  } catch (e) {
    error.value = `status: ${e.message}`;
  }
}

const SENDERS = {
  spValue: () => ["/api/pid/setpoint", { value: Number(form.spValue) }],
  filterHz: () => ["/api/pid/filter", { cutoff_hz: Number(form.filterHz) }],
  kp: () => ["/api/pid/gains", { kp: Number(form.kp) }],
  kiHz: () => ["/api/pid/gains", { ki_hz: Number(form.kiHz) }],
  kdNs: () => ["/api/pid/gains", { kd_ns: Number(form.kdNs) }],
  gateLow: () => ["/api/pid/gate", { low: Number(form.gateLow) }],
  gateHigh: () => ["/api/pid/gate", { high: Number(form.gateHigh) }],
  gateDecay: () => ["/api/pid/gate", { decay: Number(form.gateDecay) }],
  relayPct: () => ["/api/pid/relay", { amplitude: Number(form.relayPct) / 100 }],
};
async function send(key) {
  if (!dirty[key]) return;
  dirty[key] = false;
  try {
    const [path, body] = SENDERS[key]();
    if (Object.values(body).some((v) => !Number.isFinite(v))) throw new Error("not a number");
    await api.post(path, body);
    await refreshConfig();
  } catch (e) {
    fail(`${key}: ${e.message}`);
    await refreshConfig(true);
  }
}
async function setNow(path, body) {
  try {
    await api.post(path, body);
    await refreshConfig();
  } catch (e) {
    fail(e.message);
    await refreshConfig(true);
  }
}
async function post(path) {
  try {
    Object.assign(status, await api.post(path));
    error.value = "";
  } catch (e) {
    fail(e.message);
  }
}
const toggleRelay = () => setNow("/api/pid/relay", { enable: !relayOn.value });

// ---- what is in use ---------------------------------------------------------------------------------
const padOn = (p) => form.spMode === p.value;
const pickPad = (p) => { if (!padOn(p)) setNow("/api/pid/setpoint", { mode: p.value }); };
const cardOff = (c) => (c.id === "filter" && filter.bypass) || (["p", "i", "d"].includes(c.id) && relayOn.value) || (c.id === "d" && modeCfg.pi_only);
function arrowOff(a) {
  if (a.sp) return form.spMode !== a.sp;
  if (a.filt) return filter.bypass;
  if (a.bypass) return !filter.bypass;
  if (a.dterm && modeCfg.pi_only) return true;
  if (a.pid) return relayOn.value;
  if (a.relay) return !relayOn.value;
  return false;
}
const arrowsSorted = computed(() => ARROWS.map((a) => ({ ...a, off: arrowOff(a) })).sort((a, b) => Number(b.off) - Number(a.off)));

// ---- header ---------------------------------------------------------------------------------------
const summary = computed(() => {
  const parts = [];
  parts.push(relayOn.value ? `relay mode ±${round(Number(form.relayPct), 3)} % FS` : `Kp ${round(gains.kp, 4)}, fI ${fmtHz(gains.ki_hz)}, TD ${round(gains.kd_ns, 3)} ns`);
  parts.push(filter.bypass ? "error filter bypassed" : `error filter ${fmtHz(filter.cutoff_hz)}`);
  parts.push(form.spMode === "stream" ? "setpoint from the stream" : `setpoint ${round(Number(form.spValue), 4)}`);
  parts.push(`${latencyCycles.value} clocks latency`);
  return parts.join(", ") + ".";
});
const warnings = computed(() => {
  const w = [];
  if (!filter.bypass && filter.pole === 0)
    w.push({ short: "Error filter closed", long: "The error filter corner is 0 Hz (coefficient 0): it blocks the error completely, so the controller sees nothing. Set a corner or bypass it." });
  if (gateRange.high <= gateRange.low)
    w.push({ short: "Gate range empty", long: `The gate range [${round(gateRange.low, 4)}, ${round(gateRange.high, 4)}] contains (almost) no signal value, so the output stays frozen. Set low and high to the signal's valid range, e.g. −1 and 1.` });
  if (status.gated && !relayOn.value) w.push({ short: "Signal outside the gate range", long: "The signal is outside the gate range right now, so the output is frozen." });
  if (status.saturated) w.push({ short: "Output saturated", long: "The output is clamped at full scale." });
  if (relayOn.value) w.push({ short: "Relay mode on", long: "The output is the relay, not the controller. Stop the relay after tuning." });
  return w;
});
const headline = computed(() => {
  if (error.value) return { text: error.value, cls: "text-negative" };
  if (warnings.value.length) return { text: `⚠ ${warnings.value[0].short}`, cls: "text-warning" };
  return { text: summary.value, cls: "text-grey" };
});

// ---- frequency response --------------------------------------------------------------------------------
const extraDelayNs = ref(0);
const withLatency = ref(true);
const FREQS = logSpace(100, CLK_HZ / 2, 500);
function params(extra) {
  return {
    kp: gains.kp, kiHz: gains.ki_hz, kdNs: modeCfg.pi_only ? 0 : gains.kd_ns,
    filterA: filter.bypass ? 1 : Math.max(filter.pole, 1e-9),
    latencyCycles: withLatency.value ? latencyCycles.value : 0, extraDelayNs: extra, clkHz: clkHz.value,
  };
}
const response = computed(() => controllerResponse(params(Number(extraDelayNs.value) || 0), FREQS));
const responseBare = computed(() => controllerResponse({ ...params(0), latencyCycles: 0 }, FREQS));
const totalDelayNs = computed(() => (withLatency.value ? (latencyCycles.value * 1e9) / clkHz.value : 0) + (Number(extraDelayNs.value) || 0));
const responseNote = computed(() => (relayOn.value
  ? "Relay mode is on: the response below is that of the PID settings, which the output does not use at the moment."
  : `Controller ${filter.bypass ? "without" : "with"} the error filter, delay ${round(totalDelayNs.value, 1)} ns in total (a constant lag of 360° · f · delay); the faint line is the phase without any delay.`));

const plotData = computed(() => [
  { x: FREQS, y: response.value.magDb, name: "gain", mode: "lines", line: { color: "#5aa9ff", width: 2 }, xaxis: "x", yaxis: "y" },
  { x: FREQS, y: responseBare.value.phaseDeg, name: "phase, no delay", mode: "lines", line: { color: "rgba(255,255,255,0.25)", width: 1.5, dash: "dot" }, xaxis: "x2", yaxis: "y2" },
  { x: FREQS, y: response.value.phaseDeg, name: "phase", mode: "lines", line: { color: "#ff9347", width: 2 }, xaxis: "x2", yaxis: "y2" },
]);
const plotLayout = computed(() => ({
  height: 460,
  margin: { l: 60, r: 20, t: 10, b: 45 },
  showlegend: false,
  xaxis: { type: "log", anchor: "y", domain: [0, 1], showticklabels: false, matches: "x2" },
  yaxis: { title: { text: "gain (dB)" }, domain: [0.55, 1], anchor: "x" },
  xaxis2: { type: "log", anchor: "y2", domain: [0, 1], title: { text: "frequency (Hz)" }, gridcolor: "#3a3444" },
  yaxis2: { title: { text: "phase (°)" }, domain: [0, 0.45], anchor: "x2", gridcolor: "#3a3444", nticks: 8 },
  uirevision: "pid-response",
}));
const responseStats = computed(() => {
  const out = [];
  out.push({ label: "integrator unity gain", value: gains.ki_hz > 0 ? fmtHz(gains.ki_hz) : "off" });
  if (gains.kp > 0 && gains.ki_hz > 0) out.push({ label: "PI corner (I = P)", value: fmtHz(gains.ki_hz / gains.kp) });
  if (gains.kp > 0 && gains.kd_ns > 0 && !modeCfg.pi_only) out.push({ label: "PD corner (D = P)", value: fmtHz(gains.kp / (2 * Math.PI * gains.kd_ns * 1e-9)) });
  const c = crossings(FREQS, response.value.magDb, 0);
  if (c.length) {
    const f = c[c.length - 1].f;
    const idx = c[c.length - 1].index;
    out.push({ label: "last 0 dB crossing", value: fmtHz(f) });
    out.push({ label: "phase there", value: `${round(response.value.phaseDeg[idx], 1)} °` });
    out.push({ label: "of which delay", value: `${round(-360 * f * totalDelayNs.value * 1e-9, 1)} °` });
  }
  return out;
});

// ---- relay tuning ----------------------------------------------------------------------------------
const tune = reactive({ ampPct: 0, periodUs: 0 });
const tuneFreqText = computed(() => (tune.periodUs > 0 ? fmtHz(1e6 / tune.periodUs) : "–"));
const ultimate = computed(() => {
  const d = Number(form.relayPct) / 100;
  const a = Number(tune.ampPct) / 100;
  if (!(d > 0) || !(a > 0) || !(tune.periodUs > 0)) return null;
  return { ku: ultimateGain(d, a), tu: tune.periodUs * 1e-6 };
});
const rules = computed(() => {
  if (!ultimate.value) return [];
  return TUNING_RULES.map((r) => {
    const g = ruleGains(r, ultimate.value.ku, ultimate.value.tu);
    const lim = gainLimits(g, clkHz.value);
    const blocked = lim.notes.some((n) => n.includes("out of range"));
    return { ...r, ...g, ok: lim.ok, blocked, remark: lim.ok ? "" : lim.notes.join("; ") };
  });
});
async function applyRule(r) {
  try {
    await api.post("/api/pid/gains", { kp: r.kp, ki_hz: r.kiHz, kd_ns: r.kdNs });
    await refreshConfig();
    Notify.create({ type: "positive", message: `${r.name} applied`, timeout: 2500, position: "top" });
  } catch (e) {
    fail(e.message);
  }
}

// ---- scaling to the window + polling -----------------------------------------------------------------
const host = ref(null);
const scale = ref(1);
let ro = null;
function fit() {
  const w = host.value?.clientWidth ?? DW;
  scale.value = Math.min(1.3, Math.max(0.5, w / DW));
}
let timer = null;
function startPolling() {
  stopPolling();
  timer = setInterval(poll, 1000);
}
function stopPolling() {
  if (timer) clearInterval(timer);
  timer = null;
}

const STORE_KEY = "rptile2.pid.extraDelayNs";
onMounted(() => {
  try {
    const v = Number(localStorage.getItem(STORE_KEY));
    if (Number.isFinite(v)) extraDelayNs.value = v;
  } catch {
    // no storage: the field starts at 0
  }
  fit();
  ro = new ResizeObserver(fit);
  ro.observe(host.value);
  refreshConfig();
  startPolling();
});
watch(extraDelayNs, (v) => {
  try {
    localStorage.setItem(STORE_KEY, String(v ?? 0));
  } catch {
    // not persisted
  }
});
onActivated(() => {
  refreshConfig();
  startPolling();
});
onDeactivated(stopPolling);
onBeforeUnmount(() => {
  stopPolling();
  ro?.disconnect();
});
</script>

<style scoped>
.pid-tab { max-width: 1500px; }
.canvas-host { width: 100%; }
.canvas-sizer { margin: 0 auto; }
.canvas { position: relative; transform-origin: 0 0; color: rgba(255, 255, 255, 0.85); }
.box { position: absolute; box-sizing: border-box; border-radius: 20px; background: rgba(130, 140, 155, 0.16); border: 2px solid rgba(255, 255, 255, 0.22); }
.group { position: absolute; box-sizing: border-box; border-radius: 14px; border: 1px dashed rgba(255, 255, 255, 0.32); background: rgba(255, 255, 255, 0.03); }
.group-title { position: absolute; left: 14px; top: 8px; right: 10px; font-size: 13px; opacity: 0.8; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.arrows { position: absolute; left: 0; top: 0; pointer-events: none; color: rgba(255, 255, 255, 0.8); }
.arrows .inactive, .arrows g.inactive { opacity: 0.22; }
.arrows .dashed { stroke-dasharray: 6 5; }

.node { position: absolute; display: flex; align-items: center; justify-content: center; font-size: 20px; font-family: "Times New Roman", "Cambria Math", serif; cursor: help; z-index: 2; }
.node svg { position: absolute; inset: 0; }
.node polygon { fill: #232b38; stroke: rgba(255, 255, 255, 0.85); stroke-width: 2; }
.node.in polygon { stroke: #ff9800; }
.node.out polygon { stroke: #42a5f5; }
.node span { position: relative; }
.node :deep(sub) { font-size: 0.65em; }

.card-title { position: absolute; font-size: 13px; opacity: 0.8; white-space: nowrap; }
.calc {
  position: absolute; box-sizing: border-box; border-radius: 14px; border: 2px solid rgba(160, 205, 255, 0.85); background: rgba(60, 100, 160, 0.28);
  display: flex; flex-direction: column; justify-content: center; align-items: flex-start; padding: 4px 12px; cursor: help; z-index: 2;
}
.eq { font-family: "Times New Roman", "Cambria Math", serif; font-size: 16px; line-height: 1.45; white-space: nowrap; }
.eq :deep(sub), .eq :deep(sup) { font-size: 0.7em; line-height: 0; }
.inactive { opacity: 0.35; }

.pad {
  position: absolute; z-index: 3; box-sizing: border-box; display: flex; align-items: center; justify-content: center;
  font-size: 13px; cursor: pointer; user-select: none; border: 1px solid rgba(255, 255, 255, 0.5); border-radius: 6px;
  background: rgba(20, 28, 40, 0.85); color: rgba(255, 255, 255, 0.75);
}
.pad:hover { border-color: #fff; color: #fff; }
.pad.on { background: #1976d2; border-color: #90caf9; color: #fff; cursor: default; }

.field { position: absolute; z-index: 3; font-size: 13px; }
.field :deep(.q-field--dense .q-field__control), .field :deep(.q-field--dense .q-field__marginal) { height: 34px; }
.field :deep(.q-field__native) { font-size: 13px; padding-top: 12px; padding-bottom: 0; min-height: 0; }
.field :deep(.q-field__control) { background: rgba(20, 28, 40, 0.75); padding: 0 8px; }
.field :deep(.q-field__label) { font-size: 13px; top: 8px; }
.field :deep(.q-field--float .q-field__label) { transform: translateY(-40%) scale(0.8); }
.field :deep(.q-field__suffix) { font-size: 11px; padding-top: 12px; }
.field .edited :deep(.q-field__control) { box-shadow: 0 0 0 1px #ffa726; }
.field.switch { height: 34px; display: flex; align-items: center; }
.field :deep(.q-btn.outlined) { border: 1px solid rgba(255, 255, 255, 0.5); border-radius: 5px; background: rgba(20, 28, 40, 0.85); }
.field :deep(.q-toggle__track) { opacity: 1; background: rgba(255, 255, 255, 0.25); border: 1px solid rgba(255, 255, 255, 0.5); }
.caption { position: absolute; z-index: 3; font-size: 13px; opacity: 0.8; white-space: nowrap; }
.caption.relay { font-size: 12px; opacity: 0.8; }

.chip {
  position: absolute; z-index: 3; padding: 0 9px; border-radius: 10px; font-size: 11px; line-height: 18px;
  border: 1px solid rgba(255, 255, 255, 0.3); color: rgba(255, 255, 255, 0.45); cursor: help;
}
.chip.on { background: #2e7d32; border-color: #66bb6a; color: #fff; }
.chip.on.warn { background: #b26a00; border-color: #ffb74d; }
.live { position: absolute; z-index: 3; font-size: 13px; line-height: 1.45; cursor: help; white-space: nowrap; }

.headline { min-width: 0; }
.tip-title { font-weight: 600; margin-bottom: 4px; }
.tip-par + .tip-par { margin-top: 4px; }
.response-plot { width: 100%; }
.rules :deep(td), .rules :deep(th) { text-align: right; }
.rules :deep(td.text-left), .rules :deep(th.text-left) { text-align: left; }
.rules :deep(tr.bad td) { color: #ffb74d; }
</style>
