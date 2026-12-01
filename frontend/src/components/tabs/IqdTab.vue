<!--
  IQD "level 4": the signal chain of the IQ demodulation (lock-in) as a diagram, in the style of the damper
  tab. One card per computation (what rp_iqd evaluates, board-service/modules/iqd.py), arrows where data
  flows, and the settings of a block right next to it in units an operator thinks in (degrees, Hz,
  microseconds, gain ratios). A path that is not in use (the other reference, a switched-off filter stage, an
  output that does not show NA or PFD) is drawn faded, so what the settings amount to can be read from the
  picture. Every card, input and field explains itself on hover.

  Selectors are drawn as columns of pads, one pad per source with its own arrow; the lit pad is the one in use
  and only one arrow leaves the column (to the next block or to the output diamond). This holds for the
  reference (internal / external) and for the two output streams.

  The board stays the single source of truth: fields apply on Enter/blur (the board answers with the value as
  quantised by the registers), switches apply at once, and the whole configuration plus the NA / PFD states
  are polled once a second while the tab is shown. The drawing lives in a fixed design space (DW x DH) that is
  scaled to the width of the window; the module is the big rounded box, the diamonds sit on its edge
  (orange = source, blue = drain, as in the router).
-->
<template>
  <div class="iqd-tab">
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
          <!-- the module -->
          <div class="box" :style="{ left: BOX_LEFT + 'px', width: BOX_RIGHT - BOX_LEFT + 'px', top: BOX_TOP + 'px', height: BOX_BOTTOM - BOX_TOP + 'px' }" />

          <!-- the sub-modules beside the main chain: NA averaging, PFD, trigger (a frame each, with its title) -->
          <div v-for="g in GROUPS" :key="g.id" class="group" :style="{ left: g.x + 'px', top: g.y + 'px', width: g.w + 'px', height: g.h + 'px' }">
            <div class="group-title">{{ g.title }}</div>
            <q-tooltip v-if="g.tip" max-width="340px" :delay="400" anchor="top middle" self="bottom middle">{{ g.tip }}</q-tooltip>
          </div>

          <!-- arrows (behind the cards): the faded ones first, so a lit line is never hidden under a faded one -->
          <svg class="arrows" :width="DW" :height="DH" :viewBox="`0 0 ${DW} ${DH}`">
            <defs>
              <marker id="iq-head" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M1.5 1.5 L8.5 5 L1.5 8.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
              </marker>
            </defs>
            <g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path v-for="a in arrowsSorted" :key="a.id" :d="a.d" :class="{ inactive: a.off, dashed: a.dashed }" :marker-end="a.join ? null : 'url(#iq-head)'" />
            </g>
            <circle v-for="(j, i) in JUNCTIONS" :key="'j' + i" :cx="j[0]" :cy="j[1]" r="3.2" fill="currentColor" stroke="none" />
          </svg>

          <!-- input / output nodes, on the edge of the module -->
          <div
            v-for="n in NODES" :key="n.id" class="node" :class="[n.kind, { inactive: nodeOff(n) }]"
            :style="{ left: n.x - NODE_W / 2 + 'px', top: n.y - NODE_H / 2 + 'px', width: NODE_W + 'px', height: NODE_H + 'px' }"
          >
            <svg :width="NODE_W" :height="NODE_H" :viewBox="`0 0 ${NODE_W} ${NODE_H}`">
              <polygon :points="`${NODE_W / 2},2 ${NODE_W - 2},${NODE_H / 2} ${NODE_W / 2},${NODE_H - 2} 2,${NODE_H / 2}`" />
            </svg>
            <span v-html="n.html" />
            <q-tooltip max-width="320px" anchor="top middle" self="bottom middle">{{ n.tip }}</q-tooltip>
          </div>

          <!-- card titles -->
          <div v-for="c in CARDS.filter((k) => k.title)" :key="c.id + '-t'" class="card-title" :class="{ inactive: cardOff(c) }"
               :style="{ left: c.x + 4 + 'px', top: c.y - 20 + 'px' }">{{ c.title }}</div>

          <!-- computation cards -->
          <div
            v-for="c in CARDS" :key="c.id" class="calc" :class="{ inactive: cardOff(c) }"
            :style="{ left: c.x + 'px', top: c.y + 'px', width: c.w + 'px', height: c.h + 'px' }"
          >
            <div v-for="(l, i) in c.lines" :key="i" class="eq" v-html="l" />
            <q-tooltip max-width="400px" :delay="400" anchor="bottom middle" self="top middle">
              <div class="tip-title">{{ c.title || c.id }}</div>
              <div v-for="(p, i) in c.tip" :key="i" class="tip-par" v-html="p" />
            </q-tooltip>
          </div>

          <!-- selector pads: the lit pad is the one in use -->
          <div
            v-for="p in PADS" :key="p.id" class="pad" :class="{ on: padOn(p) }"
            :style="{ left: p.x + 'px', top: p.y - PAD_H / 2 + 'px', width: p.w + 'px', height: PAD_H + 'px' }"
            @click="pickPad(p)"
          >
            {{ p.label }}
            <q-tooltip max-width="340px" anchor="top middle" self="bottom middle"><span v-html="p.tip" /></q-tooltip>
          </div>

          <!-- ============== settings, each next to its block ============== -->

          <!-- internal reference -->
          <div class="field" :class="{ inactive: !internalOn }" :style="pos(100, 160, 130)">
            <q-input v-model.number="form.phaseDeg" type="number" step="1" dense outlined label="Δφ" suffix="deg" hide-bottom-space
                     :class="{ edited: dirty.phaseDeg }" @update:model-value="dirty.phaseDeg = true" @blur="send('phaseDeg')" @keyup.enter="send('phaseDeg')">
              <q-tooltip max-width="340px">
                Phase added to the incoming phase before sin / cos are looked up: it rotates the I / Q axes, e.g. to put
                the whole signal into I. Resolution 0.0055°. Compensates the delay of the signal path as well.
              </q-tooltip>
            </q-input>
          </div>
          <div class="field switch" :class="{ inactive: !internalOn }" :style="pos(100, 200)">
            <q-checkbox :model-value="sin2f" dense size="sm" label="sin at 2f" @update:model-value="(v) => setNow('/api/iqd/reference', { sin_at_2f: v })">
              <q-tooltip max-width="320px">The I channel multiplies with sin(2φ′) instead of sin(φ′): second-harmonic detection.</q-tooltip>
            </q-checkbox>
          </div>
          <div class="field switch" :class="{ inactive: !internalOn }" :style="pos(188, 200)">
            <q-checkbox :model-value="cos2f" dense size="sm" label="cos at 2f" @update:model-value="(v) => setNow('/api/iqd/reference', { cos_at_2f: v })">
              <q-tooltip max-width="320px">The Q channel multiplies with cos(2φ′) instead of cos(φ′).</q-tooltip>
            </q-checkbox>
          </div>

          <!-- low-pass: two stages, one setting for both channels (above the card) -->
          <div v-for="n in [1, 2]" :key="'st' + n">
            <div class="field switch" :style="pos(LP.x, 62 + (n - 1) * 40)">
              <q-toggle :model-value="filt['s' + n + 'On']" dense size="sm" @update:model-value="(v) => setNow('/api/iqd/filter', { ['s' + n + '_on']: v })">
                <q-tooltip max-width="320px">Stage {{ n }} in the path (off: the signal passes it unchanged). The same two stages filter the I and the Q channel.</q-tooltip>
              </q-toggle>
            </div>
            <div class="field" :class="{ inactive: !filt['s' + n + 'On'] }" :style="pos(LP.x + 48, 62 + (n - 1) * 40)">
              <q-btn-toggle
                :model-value="filt['s' + n + 'Hp']" dense no-caps unelevated toggle-color="primary" size="sm" class="seg"
                :options="[{ label: 'LP', value: false }, { label: 'HP', value: true }]"
                @update:model-value="(v) => setNow('/api/iqd/filter', { ['s' + n + '_highpass']: v })"
              />
              <q-tooltip max-width="320px">Low-pass (the demodulated signal's slow part, normal use) or high-pass (the signal minus its low-pass) with the corner set to the right.</q-tooltip>
            </div>
            <div class="field" :class="{ inactive: !filt['s' + n + 'On'] }" :style="pos(LP.x + 108, 62 + (n - 1) * 40, 102)">
              <q-input v-model.number="form['s' + n + 'Fc']" type="number" dense outlined :label="'f' + n" suffix="Hz" hide-bottom-space
                       :class="{ edited: dirty['s' + n + 'Fc'] }" @update:model-value="dirty['s' + n + 'Fc'] = true"
                       @blur="send('s' + n + 'Fc')" @keyup.enter="send('s' + n + 'Fc')">
                <q-tooltip max-width="360px">
                  Corner frequency of stage {{ n }}, first order. The board can only set powers of two (about 1.2 Hz · 2<sup>n</sup>,
                  1.2 Hz to 14 MHz): the nearest one is used and shown back here (shift n = {{ filt['s' + n + 'Shift'] }}).
                  The settling time after a frequency change is a few 1/(2π f).
                </q-tooltip>
              </q-input>
            </div>
          </div>

          <!-- gains and the clipping flags (above the card) -->
          <div class="field" :style="pos(GAIN.x, 62, 100)">
            <q-input v-model.number="form.gainI" type="number" step="0.05" dense outlined label="g I" hide-bottom-space
                     :class="{ edited: dirty.gainI }" @update:model-value="dirty.gainI = true" @blur="send('gainI')" @keyup.enter="send('gainI')">
              <q-tooltip max-width="340px">Gain of the I output, a ratio (1 = unity, range ±4). It acts after the filters, so the NA sums are not affected by it. A result beyond full scale is clamped and sets the flag below.</q-tooltip>
            </q-input>
          </div>
          <div class="field" :style="pos(GAIN.x + 112, 62, 100)">
            <q-input v-model.number="form.gainQ" type="number" step="0.05" dense outlined label="g Q" hide-bottom-space
                     :class="{ edited: dirty.gainQ }" @update:model-value="dirty.gainQ = true" @blur="send('gainQ')" @keyup.enter="send('gainQ')">
              <q-tooltip max-width="340px">Gain of the Q output, see g I. A separate register: set the same value to keep the channels equal.</q-tooltip>
            </q-input>
          </div>
          <div class="chip" :class="{ on: status.sat_i }" :style="pos(GAIN.x, 102)">
            clipped I
            <q-tooltip max-width="320px">Sticky flag: the I output exceeded full scale and was clamped at some point since the flags were last cleared. Lower g I or the signal.</q-tooltip>
          </div>
          <div class="chip" :class="{ on: status.sat_q }" :style="pos(GAIN.x + 112, 102)">
            clipped Q
            <q-tooltip max-width="320px">Sticky flag: the Q output exceeded full scale and was clamped at some point since the flags were last cleared.</q-tooltip>
          </div>
          <div class="field" :style="pos(GAIN.x + 108, 124)">
            <q-btn label="Clear flags" icon="flag" dense flat no-caps size="sm" @click="post('/api/iqd/clear-flags')">
              <q-tooltip max-width="300px">Clears the two sticky clipping flags so that the next overflow shows up again.</q-tooltip>
            </q-btn>
          </div>

          <!-- PFD -->
          <div class="field" :style="pos(PFD.x + 270, PFD.y + 36, 130)">
            <q-input v-model.number="form.pfdUs" type="number" step="10" min="0" dense outlined label="window" suffix="µs" hide-bottom-space
                     :class="{ edited: dirty.pfdUs }" @update:model-value="dirty.pfdUs = true" @blur="send('pfdUs')" @keyup.enter="send('pfdUs')">
              <q-tooltip max-width="360px">Length of the PFD measurement, started by a trigger (8 ns steps). 0 means infinite: the integral keeps running until the PFD is armed again.</q-tooltip>
            </q-input>
          </div>
          <div class="field switch" :style="pos(PFD.x + 416, PFD.y + 36)">
            <q-toggle :model-value="pfdRearm" dense size="sm" label="re-arm" @update:model-value="(v) => setNow('/api/iqd/pfd', { rearm: v })">
              <q-tooltip max-width="320px">After the window finished the PFD arms itself, so the next trigger alone starts the next measurement.</q-tooltip>
            </q-toggle>
          </div>
          <div class="field" :style="pos(PFD.x + 266, PFD.y + 76)">
            <q-btn label="Arm PFD" icon="flag" dense flat no-caps size="sm" class="outlined" @click="post('/api/iqd/pfd/arm')">
              <q-tooltip max-width="320px">Zeroes the integral and holds it until a trigger from the sources below starts the window. Arming again aborts a running one.</q-tooltip>
            </q-btn>
          </div>
          <div v-for="(c, i) in PFD_CHIPS" :key="c.key" class="chip" :class="{ on: status[c.key] }" :style="pos(PFD.x + 370 + i * 68, PFD.y + 80)">
            {{ c.label }}<q-tooltip max-width="300px">{{ c.tip }}</q-tooltip>
          </div>

          <!-- NA -->
          <div class="field" :style="pos(NA.x + 16, NA.y + 112, 112)">
            <q-input v-model.number="form.sleepUs" type="number" step="10" min="0" dense outlined label="sleep" suffix="µs" hide-bottom-space
                     :class="{ edited: dirty.sleepUs }" @update:model-value="dirty.sleepUs = true" @blur="send('sleepUs')" @keyup.enter="send('sleepUs')">
              <q-tooltip max-width="360px">Settle time after the trigger before the accumulation starts: the filters need a few time constants after the reference frequency changed. 0 means infinite: it never starts accumulating.</q-tooltip>
            </q-input>
          </div>
          <div class="field" :style="pos(NA.x + 136, NA.y + 112, 124)">
            <q-input v-model.number="form.accUs" type="number" step="100" min="0" dense outlined label="accumulate" suffix="µs" hide-bottom-space
                     :class="{ edited: dirty.accUs }" @update:model-value="dirty.accUs = true" @blur="send('accUs')" @keyup.enter="send('accUs')">
              <q-tooltip max-width="360px">Length of the accumulation window (8 ns steps). The mean in the result is the sum divided by the number of samples. 0 means infinite: it never finishes. The 48-bit sum holds about 134 ms at full scale.</q-tooltip>
            </q-input>
          </div>
          <div class="field" :style="pos(NA.x + 268, NA.y + 112, 124)">
            <q-select :model-value="naWindow" :options="NA_WINDOWS" emit-value map-options dense outlined label="output bits" hide-bottom-space
                      @update:model-value="(v) => setNow('/api/iqd/na', { window: v })">
              <q-tooltip max-width="360px">Which 16 bits of the 48-bit NA sum reach the output stream when an output is set to NA. The result shown above always uses the full sum.</q-tooltip>
            </q-select>
          </div>
          <div class="field switch" :style="pos(NA.x + 16, NA.y + 154)">
            <q-toggle :model-value="naRearm" dense size="sm" label="re-arm" @update:model-value="(v) => setNow('/api/iqd/na', { rearm: v })">
              <q-tooltip max-width="320px">After a finished measurement the NA arms itself, so the next trigger alone starts the next sweep point.</q-tooltip>
            </q-toggle>
          </div>
          <div class="field" :style="pos(NA.x + 110, NA.y + 156)">
            <q-btn label="Arm NA" icon="flag" dense flat no-caps size="sm" class="outlined" @click="post('/api/iqd/na/arm')">
              <q-tooltip max-width="320px">Arms the averaging: it waits for a trigger from the sources below, then sleeps, accumulates and finishes. Arming again aborts a running measurement.</q-tooltip>
            </q-btn>
          </div>
          <div class="field" :style="pos(NA.x + 206, NA.y + 156)">
            <q-btn label="Read result" icon="download" dense flat no-caps size="sm" class="outlined" @click="readResult">
              <q-tooltip max-width="340px">
                Reads the last NA measurement: the 48-bit sums divided by the number of samples (mean I, Q in % of full
                scale, before the gains), the amplitude 2·√(I²+Q²) and the phase atan2(Q, I) of the signal relative to the
                reference (valid for references of unit amplitude). It is also read when a measurement finishes.
              </q-tooltip>
            </q-btn>
          </div>
          <div class="chip" :class="{ on: result.valid }" :style="pos(NA.x + 326, NA.y + 158)">{{ result.valid ? 'valid' : 'no result' }}</div>
          <div v-for="(c, i) in NA_CHIPS" :key="c.key" class="chip" :class="{ on: status[c.key] }" :style="pos(NA.x + 16 + i * 76, NA.y + 196)">
            {{ c.label }}<q-tooltip max-width="300px">{{ c.tip }}</q-tooltip>
          </div>

          <!-- NA result, beside the card -->
          <div class="live" :style="pos(NA.x + 250, NA.y + 34, 150)">
            <div class="live-row">mean I <b>{{ fmtPct(result.mean_i) }}</b></div>
            <div class="live-row">mean Q <b>{{ fmtPct(result.mean_q) }}</b></div>
            <div class="live-row">amplitude <b>{{ fmtPct(result.amplitude) }}</b></div>
            <div class="live-row">phase <b>{{ result.phase_deg === undefined ? '–' : round(result.phase_deg, 2) + ' °' }}</b></div>
            <q-tooltip max-width="320px">The last finished NA measurement, in % of full scale before the gains (amplitude = 2·√(I²+Q²), phase = atan2(Q, I)).</q-tooltip>
          </div>

          <!-- trigger sources -->
          <div v-for="(s, i) in triggers" :key="s.name" class="field switch" :style="pos(TRIG.x + 14 + (i % 4) * 96, TRIG.y + 26 + Math.floor(i / 4) * 24)">
            <q-checkbox :model-value="s.enabled" dense size="sm" :label="s.name" @update:model-value="(v) => setTrigger(s.name, v)">
              <q-tooltip max-width="300px">{{ s.label }}</q-tooltip>
            </q-checkbox>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, reactive, ref, watch } from "vue";
import { Notify } from "quasar";
import { api } from "../../api";

// ---- drawing: design space and geometry ------------------------------------------------------
// Everything is placed by hand in this one coordinate system; the arrows below use the same numbers.
// Lanes: the reference leaves its selector at x = 380 and branches to the PFD at x = 394, the signal
// runs along y = 420 and rises to the mixer at x = 465, the low-pass output branches to the NA at x = 786.
// The two outputs are collected on the right: out0 at x = 1116, out1 at x = 1132.
const DW = 1240;
const BOX_LEFT = 40;
const BOX_RIGHT = 1200;
const BOX_TOP = 31;
const BOX_BOTTOM = 810;
const DH = BOX_BOTTOM + 31;
const NODE_W = 76;
const NODE_H = 54;
const PAD_H = 26;
const pos = (x, y, w) => ({ left: x + "px", top: y + "px", ...(w ? { width: w + "px" } : {}) });

const LP = { x: 556, y: 178, w: 210, h: 74 };
const GAIN = { x: 804, y: 178, w: 110, h: 74 };
const NA = { x: 500, y: 290, w: 408, h: 226 };
const TRIG = { x: 500, y: 534, w: 408, h: 96 };
const PFD = { x: 100, y: 650, w: 560, h: 136 };

const NODES = [
  { id: "phase", x: BOX_LEFT, y: 112, kind: "in", html: "φ",
    tip: "Phase input (input 1): the phase counter of an ASG2 channel, 16 bits. Route ASG2 'asg_b' here and set the ASG's channel B output to channel A's phase. Used by the internal reference and, with it, by the PFD." },
  { id: "refI", x: BOX_LEFT, y: 288, kind: "in", html: "s<sub>ext</sub>",
    tip: "External reference for the I channel (input 2): any signal routed here replaces sin when the reference is set to external. Its sign is also what the PFD compares the signal with then." },
  { id: "refQ", x: BOX_LEFT, y: 346, kind: "in", html: "c<sub>ext</sub>",
    tip: "External reference for the Q channel (input 3): replaces cos when the reference is set to external." },
  { id: "x", x: BOX_LEFT, y: 420, kind: "in", html: "x",
    tip: "Signal input (input 0): the signal to demodulate, as a fraction of full scale (e.g. the QPD, or a filtered ADC channel)." },
  { id: "outI", x: BOX_RIGHT, y: 196, kind: "out", html: "I",
    tip: "First output stream (out₀): the live I or the NA I, whichever is lit on the left. Route it to a DAC, the scope or another module in the Router tab." },
  { id: "outQ", x: BOX_RIGHT, y: 262, kind: "out", html: "Q",
    tip: "Second output stream (out₁): the live Q, the NA Q or the PFD integral, whichever is lit on the left." },
];

// the sub-modules beside the main chain (a frame each)
const GROUPS = [
  { id: "na", ...NA, title: "NA averaging (network analyzer)" },
  { id: "trig", ...TRIG, title: "trigger sources (any ticked one starts a measurement)",
    tip: "The shared trigger bus. Any ticked source starts an armed NA or PFD measurement." },
  { id: "pfd", ...PFD, title: "PFD (phase-frequency detector)" },
];

const CARDS = [
  {
    id: "int", title: "internal reference", x: 100, y: 76, w: 170, h: 72,
    lines: ["φ′ = φ + Δφ", "s = sin φ′ , c = cos φ′"],
    tip: [
      "A sine and a cosine of the phase counter on input φ, from a 13-bit table (8192 entries, full period). The cosine is the sine a quarter turn later.",
      "Δφ shifts both; the two 2f options replace the phase by twice the phase for one of the references each.",
      "Phase-locked to whatever the ASG channel drives, since both use the same accumulator.",
    ],
  },
  {
    id: "ext", title: "external reference", x: 100, y: 262, w: 170, h: 110,
    lines: ["s = s<sub>ext</sub>", "c = c<sub>ext</sub>"],
    tip: [
      "The two streams on inputs 2 and 3 are used as they are, as Q1.15 numbers: any two signals, not only a sine and a cosine. The module is then a plain multiplier, low-pass and output.",
      "A value of −1.0 is clamped to just above it (the multiplier needs that). Δφ and the 2f options do not apply.",
      "Signal and references are time-aligned: all arrive through one register.",
    ],
  },
  {
    id: "mix", title: "mixer", x: 410, y: 178, w: 110, h: 74,
    lines: ["I<sub>0</sub> = x · s", "Q<sub>0</sub> = x · c"],
    tip: [
      "The signal multiplied by the two references (two DSP multipliers). With a sine and a cosine reference the slow parts of I<sub>0</sub> and Q<sub>0</sub> are the in-phase and quadrature components of the signal at the reference frequency: A/2·cos φ and A/2·sin φ.",
      "Everything at other frequencies is left as a fast ripple for the low-pass to remove.",
    ],
  },
  {
    id: "lp", title: "low-pass", ...LP,
    lines: ["I<sub>1</sub> = LP₂(LP₁(I<sub>0</sub>))", "Q<sub>1</sub> = LP₂(LP₁(Q<sub>0</sub>))"],
    tip: [
      "Two cascaded first-order filters per channel; each is a single-pole IIR with the corner set to a power of two. The same settings apply to I and Q.",
      "A stage can be a high-pass or be switched off. The values are kept at 24 bits here, rounded only after the gain.",
      "The NA block taps its sums from here, before the gain.",
    ],
  },
  {
    id: "gain", title: "gain", ...GAIN,
    lines: ["I = g<sub>I</sub> · I<sub>1</sub>", "Q = g<sub>Q</sub> · Q<sub>1</sub>"],
    tip: [
      "A multiplier per channel (ratio, ±4), then rounding to 16 bits and clamping at full scale.",
      "Whenever the result is clamped, a sticky flag (clipped I / clipped Q) is set; it stays set until it is cleared.",
    ],
  },
  {
    id: "pfd", title: null, x: PFD.x + 16, y: PFD.y + 36, w: 236, h: 84,
    lines: ["e₁ = edges of sign x", "e₂ = edges of the reference sign", "∫ = Σ (e₁ − e₂)"],
    tip: [
      "Counts the rising edges of the signal's sign and of the reference's sign: the phase counter's top bit with the internal reference, the sign of input s<sub>ext</sub> with the external one (both are a square wave at the reference frequency). Their difference, summed over the window, is the number of cycles one is ahead of the other.",
      "Zero when signal and reference have the same frequency; the sign tells which is faster and the size how far apart they are. Use it to find the signal's frequency when it is too far from the reference for I / Q to be slow.",
      "The integral only appears on out₁ (select PFD).",
    ],
  },
  {
    id: "na", title: null, x: NA.x + 16, y: NA.y + 36, w: 226, h: 66,
    lines: ["trigger → sleep → accumulate", "Σ I<sub>1</sub>, Σ Q<sub>1</sub> over the window"],
    tip: [
      "One measurement point of a frequency response: after a trigger, wait for the filters to settle (sleep), then add up I<sub>1</sub> and Q<sub>1</sub> for the accumulation time. The sums (48 bits, unrounded, before the gains) give the mean I and Q of the signal, hence its amplitude and phase relative to the reference.",
      "With re-arm on, every further trigger starts the next point with no software involved: let an ASG step the frequency and send a trigger after each step.",
    ],
  },
];

// selector pads: one per source, the lit one is in use. `sel` is the setting it writes.
const PAD_X = 296;        // reference selector
const OUT_X = 1034;       // output selectors
const R_PFD = PFD.y + 72; // row of the PFD pad
const PADS = [
  { id: "ref-int", x: PAD_X, y: 112, w: 72, label: "internal", kind: "ref", value: "phase",
    tip: "Reference source: sin and cos are generated here from the phase counter on input φ. Also what the PFD compares the signal with." },
  { id: "ref-ext", x: PAD_X, y: 317, w: 72, label: "external", kind: "ref", value: "external",
    tip: "Reference source: the signals routed to s<sub>ext</sub> and c<sub>ext</sub> in the Router tab, used as they are. The PFD then compares the signal with the sign of s<sub>ext</sub>." },
  { id: "o0-live", x: OUT_X, y: 196, w: 70, label: "I", kind: "out0", value: "live",
    tip: "out₀ carries the live I (after the gain)." },
  { id: "o0-na", x: OUT_X, y: 340, w: 70, label: "NA I", kind: "out0", value: "na",
    tip: "out₀ carries the NA-accumulated I (the 16-bit window chosen in the NA block)." },
  { id: "o1-live", x: OUT_X, y: 236, w: 70, label: "Q", kind: "out1", value: "live",
    tip: "out₁ carries the live Q (after the gain)." },
  { id: "o1-na", x: OUT_X, y: 388, w: 70, label: "NA Q", kind: "out1", value: "na",
    tip: "out₁ carries the NA-accumulated Q (the 16-bit window chosen in the NA block)." },
  { id: "o1-pfd", x: OUT_X, y: R_PFD, w: 70, label: "PFD", kind: "out1", value: "pfd",
    tip: "out₁ carries the PFD integral. It is only visible on this stream (route the output to the scope), no register shows it." },
];

// the arrows. `join`: a line that ends in a junction, no head; `on`: the pad that has to be lit for it to be lit
// (`ref` for the reference cards, which are faded when the other reference is selected). A hop (A r r 0 0 1) marks
// the two places where one line passes over another.
const ARROWS = [
  { id: "phase-int", d: "M78 112 L98 112", ref: "int" },
  { id: "refI-ext", d: "M78 288 L98 288", ref: "ext" },
  { id: "refQ-ext", d: "M78 346 L98 346", ref: "ext" },
  { id: "int-pad", d: "M272 112 L294 112", ref: "int" },
  { id: "ext-pad", d: "M272 317 L294 317", ref: "ext" },
  { id: "pad-int", d: "M368 112 L380 112 L380 215", join: true, ref: "int" },
  { id: "pad-ext", d: "M368 317 L380 317 L380 215", join: true, ref: "ext" },
  { id: "ref-mix", d: "M380 215 L408 215" },
  { id: "x-mix", d: "M78 420 L388 420 A6 6 0 0 1 400 420 L465 420 L465 254" },
  { id: "mix-lp", d: "M522 215 L554 215" },
  { id: "lp-gain", d: "M768 215 L802 215" },
  // out0
  { id: "gI-pad", d: "M916 196 L1032 196", on: "o0-live" },
  { id: "pad-I", d: "M1104 196 L1116 196", join: true, on: "o0-live" },
  { id: "naI-pad", d: `M${NA.x + NA.w} 340 L1032 340`, on: "o0-na" },
  { id: "pad-naI", d: "M1104 340 L1116 340 L1116 196", join: true, on: "o0-na" },
  { id: "out0", d: "M1116 196 L1160 196" },
  // out1
  { id: "gQ-pad", d: "M916 236 L1032 236", on: "o1-live" },
  { id: "pad-Q", d: "M1104 236 L1110 236 A6 6 0 0 1 1122 236 L1132 236 L1132 262", join: true, on: "o1-live" },
  { id: "naQ-pad", d: `M${NA.x + NA.w} 388 L1032 388`, on: "o1-na" },
  { id: "pad-naQ", d: "M1104 388 L1132 388 L1132 262", join: true, on: "o1-na" },
  { id: "pfd-pad", d: `M${PFD.x + PFD.w} ${R_PFD} L1032 ${R_PFD}`, on: "o1-pfd" },
  { id: "pad-pfd", d: `M1104 ${R_PFD} L1132 ${R_PFD} L1132 262`, join: true, on: "o1-pfd" },
  { id: "out1", d: "M1132 262 L1160 262" },
  // taps into the measurements
  { id: "lp-na", d: `M786 215 L786 ${NA.y - 2}`, dashed: true },
  { id: "x-pfd", d: `M150 420 L150 ${PFD.y - 2}`, dashed: true },
  { id: "ref-pfd", d: `M394 215 L394 ${PFD.y - 2}`, dashed: true },
  { id: "trig-na", d: `M704 ${TRIG.y} L704 ${NA.y + NA.h + 2}`, dashed: true, trigger: true },
  { id: "trig-pfd", d: `M600 ${TRIG.y + TRIG.h} L600 ${PFD.y - 2}`, dashed: true, trigger: true },
];
const JUNCTIONS = [[380, 215], [394, 215], [150, 420], [786, 215], [1116, 196], [1132, 262]];

const PFD_CHIPS = [
  { key: "pfd_armed", label: "armed", tip: "The PFD is armed: its integral is zero and it waits for a trigger." },
  { key: "pfd_active", label: "active", tip: "The measurement window is running and the integral is counting." },
  { key: "pfd_finished", label: "finished", tip: "The window ended; the integral holds its final value until the PFD is armed again." },
];
const NA_CHIPS = [
  { key: "na_armed", label: "armed", tip: "The NA is armed and waits for a trigger." },
  { key: "na_sleeping", label: "sleeping", tip: "The settle delay after the trigger is running." },
  { key: "na_accumulating", label: "adding", tip: "The sums are being accumulated (the result is not valid yet)." },
  { key: "na_finished", label: "finished", tip: "The window ended; the sums hold their final values until the NA is armed again." },
];
const NA_WINDOWS = [
  { label: "bits 47…32", value: "bits_47_32" },
  { label: "bits 39…24", value: "bits_39_24" },
  { label: "bits 31…16", value: "bits_31_16" },
  { label: "bits 23…8", value: "bits_23_8" },
  { label: "bits 15…0", value: "bits_15_0" },
];

// ---- state --------------------------------------------------------------------------------------
const refSel = ref("phase");
const sin2f = ref(false);
const cos2f = ref(false);
const out0 = ref("live");
const out1 = ref("live");
const naWindow = ref("bits_31_16");
const naRearm = ref(false);
const pfdRearm = ref(false);
const filt = reactive({ s1On: false, s1Hp: false, s1Shift: 0, s2On: false, s2Hp: false, s2Shift: 0 });
const triggers = ref([]);
const form = reactive({ phaseDeg: 0, s1Fc: 0, s2Fc: 0, gainI: 1, gainQ: 1, sleepUs: 0, accUs: 0, pfdUs: 0 });
const dirty = reactive({});            // a field was typed into and not sent yet
const status = reactive({ pfd_armed: false, pfd_active: false, pfd_finished: false, na_armed: false, na_sleeping: false, na_accumulating: false, na_finished: false, sat_i: false, sat_q: false });
const result = reactive({ valid: false });
const error = ref("");

const round = (v, d = 6) => (Number.isFinite(v) ? Math.round(v * 10 ** d) / 10 ** d : v);
const sig = (v, n = 4) => (Number.isFinite(v) ? Number(v.toPrecision(n)) : v);
const fmtPct = (v) => (Number.isFinite(v) ? `${(v * 100).toFixed(4)} %` : "–");

// A field that is being typed into (dirty, not sent yet) is left alone, so the periodic read-back of the
// board never overwrites an edit in progress; `force` (after a failed edit) puts the board's value back.
function put(key, value, force) {
  if (force || !dirty[key]) {
    form[key] = value;
    dirty[key] = false;
  }
}
function takeConfig(c, force = false) {
  const r = c.reference;
  refSel.value = r.ref_sel;
  sin2f.value = !!r.sin_at_2f;
  cos2f.value = !!r.cos_at_2f;
  put("phaseDeg", round(r.phase_shift_deg, 3), force);
  const f = c.filter;
  for (const n of [1, 2]) {
    filt[`s${n}On`] = !!f[`s${n}_on`];
    filt[`s${n}Hp`] = !!f[`s${n}_highpass`];
    filt[`s${n}Shift`] = f[`s${n}_shift`];
    put(`s${n}Fc`, sig(f[`s${n}_cutoff_hz`]), force);
  }
  out0.value = c.output.out0;
  out1.value = c.output.out1;
  put("gainI", round(c.output.gain_i, 4), force);
  put("gainQ", round(c.output.gain_q, 4), force);
  put("sleepUs", round(c.na.sleep_us, 3), force);
  put("accUs", round(c.na.acc_us, 3), force);
  naWindow.value = c.na.window;
  naRearm.value = !!c.na.rearm;
  put("pfdUs", round(c.pfd.window_us, 3), force);
  pfdRearm.value = !!c.pfd.rearm;
  triggers.value = c.triggers.sources;
  takeStatus(c.status);
}
function takeStatus(s) {
  Object.assign(status, s);
}

// the diagram is taller than the window, so the message in the header alone could go unseen
function fail(message) {
  error.value = message;
  Notify.create({ type: "negative", message, timeout: 6000, position: "top" });
}

// a failed edit reads the board back (the field returns to what the board has) but keeps its message
async function refreshConfig(keepError = false) {
  try {
    takeConfig(await api.get("/api/iqd/config"), keepError);
    if (!keepError) error.value = "";
  } catch (e) {
    fail(e.message);
  }
}
async function poll() {
  try {
    takeConfig(await api.get("/api/iqd/config"));
    if (error.value.startsWith("status:")) error.value = "";
  } catch (e) {
    error.value = `status: ${e.message}`;     // polled every second: a line in the header, no pop-up each time
  }
}

// each numeric field -> the call that applies it
const SENDERS = {
  phaseDeg: () => ["/api/iqd/reference", { phase_shift_deg: Number(form.phaseDeg) }],
  s1Fc: () => ["/api/iqd/filter", { s1_cutoff_hz: Number(form.s1Fc) }],
  s2Fc: () => ["/api/iqd/filter", { s2_cutoff_hz: Number(form.s2Fc) }],
  gainI: () => ["/api/iqd/output", { gain_i: Number(form.gainI) }],
  gainQ: () => ["/api/iqd/output", { gain_q: Number(form.gainQ) }],
  sleepUs: () => ["/api/iqd/na", { sleep_us: Number(form.sleepUs) }],
  accUs: () => ["/api/iqd/na", { acc_us: Number(form.accUs) }],
  pfdUs: () => ["/api/iqd/pfd", { window_us: Number(form.pfdUs) }],
};
async function send(key) {
  if (!dirty[key]) return;          // blur after Enter, or focus passing through: nothing was edited
  dirty[key] = false;
  try {
    const [path, body] = SENDERS[key]();
    if (Object.values(body).some((v) => !Number.isFinite(v))) throw new Error("not a number");
    await api.post(path, body);
    await refreshConfig();          // the board answers with the value as quantised by the registers
  } catch (e) {
    fail(`${key}: ${e.message}`);
    await refreshConfig(true);
  }
}
// switches, selects and checkboxes apply at once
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
    takeStatus(await api.post(path));
    error.value = "";
  } catch (e) {
    fail(e.message);
  }
}
async function setTrigger(name, on) {
  const names = triggers.value.filter((s) => (s.name === name ? on : s.enabled)).map((s) => s.name);
  try {
    triggers.value = (await api.post("/api/iqd/triggers", { sources: names })).sources;
  } catch (e) {
    fail(e.message);
    await refreshConfig(true);
  }
}
async function readResult() {
  try {
    const r = await api.get("/api/iqd/na/result");
    for (const k of Object.keys(result)) delete result[k];
    Object.assign(result, r.valid ? r : { valid: false });
    if (!r.valid && !r.cycles) fail("the accumulation window is 0 (infinite): there is no result");
  } catch (e) {
    fail(e.message);
  }
}
// a finishing measurement is read without being asked
watch(() => status.na_finished, (now, before) => { if (now && !before) readResult(); });

// ---- what is in use ---------------------------------------------------------------------------------
const internalOn = computed(() => refSel.value === "phase");
const triggerOn = computed(() => triggers.value.some((s) => s.enabled));
const naShown = computed(() => out0.value === "na" || out1.value === "na");
const pfdShown = computed(() => out1.value === "pfd");
const liveShown = computed(() => out0.value === "live" || out1.value === "live");
const cardOff = (c) => (c.id === "int" && !internalOn.value) || (c.id === "ext" && internalOn.value);
const nodeOff = (n) => (n.id === "refI" || n.id === "refQ") && internalOn.value;
// a pad is lit when its source is the one selected (reference selector, out0, out1)
function padOn(p) {
  if (p.kind === "ref") return refSel.value === p.value;
  return (p.kind === "out0" ? out0.value : out1.value) === p.value;
}
function pickPad(p) {
  if (padOn(p)) return;
  if (p.kind === "ref") setNow("/api/iqd/reference", { ref_sel: p.value });
  else setNow("/api/iqd/output", { [p.kind]: p.value });
}
function arrowOff(a) {
  if (a.ref === "int") return !internalOn.value;
  if (a.ref === "ext") return internalOn.value;
  if (a.on) return !padOn(PADS.find((p) => p.id === a.on));
  if (a.trigger) return !triggerOn.value;
  return false;
}
// faded lines are drawn first so a lit line that shares a stretch with a faded one stays on top
const arrowsSorted = computed(() => ARROWS.map((a) => ({ ...a, off: arrowOff(a) })).sort((a, b) => Number(b.off) - Number(a.off)));

// ---- header ---------------------------------------------------------------------------------------
const fmtUs = (us) => (us === 0 ? "∞" : us >= 1000 ? `${round(us / 1000, 3)} ms` : `${round(us, 3)} µs`);
const summary = computed(() => {
  const parts = [];
  parts.push(internalOn.value
    ? `reference from the phase input${Number(form.phaseDeg) ? ` shifted by ${round(Number(form.phaseDeg), 3)}°` : ""}${sin2f.value || cos2f.value ? " (2f on a channel)" : ""}`
    : "external reference on inputs 2 and 3");
  const stages = [1, 2].filter((n) => filt[`s${n}On`]).map((n) => `${filt[`s${n}Hp`] ? "HP" : "LP"} ${sig(form[`s${n}Fc`], 3)} Hz`);
  parts.push(stages.length ? `filter ${stages.join(" + ")}` : "filter off");
  parts.push(`gains ${round(Number(form.gainI), 3)} / ${round(Number(form.gainQ), 3)}`);
  parts.push(`outputs ${out0.value === "live" ? "I" : "NA I"} / ${out1.value === "live" ? "Q" : out1.value === "na" ? "NA Q" : "PFD"}`);
  return parts.join(", ") + ".";
});
const warnings = computed(() => {
  const w = [];
  if ((naShown.value || status.na_armed) && !triggerOn.value)
    w.push({ short: "No trigger source", long: "NA / PFD measurements start on a trigger, but no trigger source is ticked: an armed measurement never starts." });
  if (naShown.value && Number(form.accUs) === 0)
    w.push({ short: "NA window is 0 (infinite)", long: "The NA accumulation window is 0 = infinite: it never finishes, so there is never a result." });
  if (naShown.value && Number(form.sleepUs) === 0)
    w.push({ short: "NA sleep is 0 (infinite)", long: "The NA sleep time is 0 = infinite: it never starts accumulating." });
  if (status.sat_i || status.sat_q)
    w.push({ short: "Output clipped", long: `The ${[status.sat_i && "I", status.sat_q && "Q"].filter(Boolean).join(" and ")} output was clamped at full scale (sticky flag): lower the gain or the signal, then clear the flags.` });
  return w;
});
const headline = computed(() => {
  if (error.value) return { text: error.value, cls: "text-negative" };
  if (warnings.value.length) return { text: `⚠ ${warnings.value[0].short}`, cls: "text-warning" };
  return { text: summary.value, cls: "text-grey" };
});

// ---- scaling to the window + polling -----------------------------------------------------------------
const host = ref(null);
const scale = ref(1);
let ro = null;
function fit() {
  const w = host.value?.clientWidth ?? DW;
  scale.value = Math.min(1.4, Math.max(0.5, w / DW));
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
onMounted(() => {
  fit();
  ro = new ResizeObserver(fit);
  ro.observe(host.value);
  refreshConfig();
  startPolling();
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
/* sans-serif everywhere (the app's font); only the equations and the signal symbols are serif */
.iqd-tab { max-width: 1500px; }
.canvas-host { width: 100%; }
.canvas-sizer { margin: 0 auto; }
.canvas {
  position: relative;
  transform-origin: 0 0;
  color: rgba(255, 255, 255, 0.85);
}
.box {
  position: absolute;
  box-sizing: border-box;
  border-radius: 20px;
  background: rgba(130, 140, 155, 0.16);
  border: 2px solid rgba(255, 255, 255, 0.22);
}
.group {
  position: absolute; box-sizing: border-box;
  border-radius: 14px; border: 1px dashed rgba(255, 255, 255, 0.32);
  background: rgba(255, 255, 255, 0.03);
}
.group-title { position: absolute; left: 14px; top: 8px; right: 10px; font-size: 13px; opacity: 0.8; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.arrows { position: absolute; left: 0; top: 0; pointer-events: none; color: rgba(255, 255, 255, 0.8); }
.arrows .inactive { opacity: 0.22; }
.arrows .dashed { stroke-dasharray: 6 5; }

.node { position: absolute; display: flex; align-items: center; justify-content: center; font-size: 20px; font-family: "Times New Roman", "Cambria Math", serif; cursor: help; z-index: 2; }
.node svg { position: absolute; inset: 0; }
.node polygon { fill: #232b38; stroke: rgba(255, 255, 255, 0.85); stroke-width: 2; }
.node.in polygon { stroke: #ff9800; }     /* source: orange */
.node.out polygon { stroke: #42a5f5; }    /* drain: blue */
.node span { position: relative; }
.node :deep(sub) { font-size: 0.65em; }

.card-title { position: absolute; font-size: 13px; opacity: 0.8; white-space: nowrap; }
.calc {
  position: absolute; box-sizing: border-box;
  border-radius: 14px; border: 2px solid rgba(160, 205, 255, 0.85);
  background: rgba(60, 100, 160, 0.28);
  display: flex; flex-direction: column; justify-content: center; align-items: flex-start;
  padding: 4px 12px; cursor: help; z-index: 2;
}
.eq { font-family: "Times New Roman", "Cambria Math", serif; font-size: 16px; line-height: 1.45; white-space: nowrap; }
.eq :deep(sub), .eq :deep(sup) { font-size: 0.7em; line-height: 0; }
.inactive { opacity: 0.35; }

/* selector pads: outlined, the one in use filled */
.pad {
  position: absolute; z-index: 3; box-sizing: border-box;
  display: flex; align-items: center; justify-content: center;
  font-size: 13px; cursor: pointer; user-select: none;
  border: 1px solid rgba(255, 255, 255, 0.5); border-radius: 6px;
  background: rgba(20, 28, 40, 0.85); color: rgba(255, 255, 255, 0.75);
}
.pad:hover { border-color: #fff; color: #fff; }
.pad.on { background: #1976d2; border-color: #90caf9; color: #fff; cursor: default; }

.field { position: absolute; z-index: 3; font-size: 13px; }
.field :deep(.q-field--dense .q-field__control),
.field :deep(.q-field--dense .q-field__marginal) { height: 34px; }
.field :deep(.q-field__native) { font-size: 13px; padding-top: 12px; padding-bottom: 0; min-height: 0; }
.field :deep(.q-field__control) { background: rgba(20, 28, 40, 0.75); padding: 0 8px; }
.field :deep(.q-field__label) { font-size: 13px; top: 8px; }
.field :deep(.q-field--float .q-field__label) { transform: translateY(-40%) scale(0.8); }
.field :deep(.q-field__suffix) { font-size: 11px; padding-top: 12px; }
.field .edited :deep(.q-field__control) { box-shadow: 0 0 0 1px #ffa726; }
.field.switch { height: 34px; display: flex; align-items: center; }
/* segmented switches and flat buttons get an outline, so they read as controls */
.field :deep(.seg) { border: 1px solid rgba(255, 255, 255, 0.5); border-radius: 5px; background: rgba(20, 28, 40, 0.85); }
.field :deep(.seg .q-btn) { padding: 2px 10px; }
.field :deep(.q-btn.outlined) { border: 1px solid rgba(255, 255, 255, 0.5); border-radius: 5px; background: rgba(20, 28, 40, 0.85); }
.field :deep(.q-toggle__track) { opacity: 1; background: rgba(255, 255, 255, 0.25); border: 1px solid rgba(255, 255, 255, 0.5); }
.caption { position: absolute; z-index: 3; font-size: 12px; opacity: 0.7; font-family: "Times New Roman", "Cambria Math", serif; }

.chip {
  position: absolute; z-index: 3;
  padding: 0 9px; border-radius: 10px; font-size: 11px; line-height: 18px;
  border: 1px solid rgba(255, 255, 255, 0.3); color: rgba(255, 255, 255, 0.45); cursor: help;
}
.chip.on { background: #2e7d32; border-color: #66bb6a; color: #fff; }

.live { position: absolute; z-index: 3; font-size: 13px; line-height: 1.45; }
.live-row { cursor: help; white-space: nowrap; }

.headline { min-width: 0; }
.tip-title { font-weight: 600; margin-bottom: 4px; }
.tip-par + .tip-par { margin-top: 4px; }
</style>
