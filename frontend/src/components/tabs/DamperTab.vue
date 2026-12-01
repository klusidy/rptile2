<!--
  Damper "level 4": the signal chain of the cold-damping force as a diagram. One card per computation
  (the equations the core evaluates, board-service/modules/damper.py), arrows where data flows, and the
  parameters of a card right next to it, in units an operator thinks in (degrees, volts at the DAC,
  microseconds, percent of full scale). Every card, input and field explains itself on hover.

  The board stays the single source of truth: fields apply on Enter/blur (the board answers with the value
  as quantised by the registers), the live part (measured radius, sticky limit/saturation flags) is
  polled once a second while the tab is shown. The output switch is the only dangerous control: it is
  off after every restart (by design, never persisted) and has to be switched on here on purpose.

  The module is the big rounded box; the diamonds sit on its edge (orange = source, blue = drain, as in the
  router). The drawing lives in a fixed design space (DW x DH) that is scaled to the width of the window.
-->
<template>
  <div class="damper-tab">
    <!-- header: the one dangerous switch, and the state in a sentence -->
    <q-card flat bordered class="q-mb-sm">
      <q-card-section class="row items-center no-wrap q-gutter-x-md q-py-sm">
        <q-toggle
          :model-value="enable" size="lg" dense
          :label="enable ? 'Force output ON' : 'Force output off'" class="text-subtitle1"
          @update:model-value="setEnable"
        >
          <q-tooltip max-width="320px">
            The master switch. Off, the damper outputs exactly zero whatever the settings below say. It is off
            after every board restart and is never stored, so a restart can not start the damping by itself.
            Everything else is already in place when the output is switched on.
          </q-tooltip>
        </q-toggle>
        <!-- one line, never taller: the most important message wins, the rest is in the tooltip -->
        <div class="col text-caption ellipsis headline" :class="headline.cls">
          {{ headline.text }}
          <q-tooltip max-width="460px" anchor="bottom left" self="top left">
            <div v-if="error">{{ error }}</div>
            <div v-for="w in warnings" :key="w.long">⚠ {{ w.long }}</div>
            <div>{{ summary }}</div>
          </q-tooltip>
        </div>
        <q-btn label="Defaults" icon="restart_alt" dense flat no-caps @click="applyDefaults">
          <q-tooltip max-width="320px">
            Gain 0 and both output limits 1.0 (full DAC range), the starting values of a new board. Anti-curl,
            rotation, radial feedback and the output switch stay as they are.
          </q-tooltip>
        </q-btn>
        <q-btn label="Refresh" icon="refresh" dense flat no-caps @click="refreshAll" />
      </q-card-section>
    </q-card>

    <div ref="host" class="canvas-host">
      <div class="canvas-sizer" :style="{ width: DW * scale + 'px', height: DH * scale + 'px' }">
        <div class="canvas" :style="{ width: DW + 'px', height: DH + 'px', transform: `scale(${scale})` }">
          <!-- the module -->
          <div class="box" :style="{ top: BOX_TOP + 'px', height: BOX_BOTTOM - BOX_TOP + 'px' }" />

          <!-- arrows (behind the cards) -->
          <svg class="arrows" :width="DW" :height="DH" :viewBox="`0 0 ${DW} ${DH}`">
            <defs>
              <marker id="dm-head" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M1.5 1.5 L8.5 5 L1.5 8.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
              </marker>
            </defs>
            <g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" marker-end="url(#dm-head)">
              <path v-for="a in ARROWS" :key="a.id" :d="a.d" :class="{ inactive: (a.radial && !radialOn) || (a.kappa && !kappaOn) }" />
            </g>
          </svg>

          <!-- input / output nodes, on the edge of the module -->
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

          <!-- card titles -->
          <div v-for="c in CARDS" :key="c.id + '-t'" class="card-title"
               :style="c.titleRight ? { left: c.x + c.w - 4 + 'px', top: c.y - 20 + 'px', transform: 'translateX(-100%)' } : { left: c.x + 4 + 'px', top: c.y - 20 + 'px' }"
               :class="{ inactive: cardOff(c) }">
            {{ c.title }}
          </div>

          <!-- computation cards -->
          <div
            v-for="c in CARDS" :key="c.id" class="calc"
            :class="{ inactive: cardOff(c) }"
            :style="{ left: c.x + 'px', top: c.y + 'px', width: c.w + 'px', height: c.h + 'px' }"
          >
            <div v-for="(l, i) in c.lines" :key="i" class="eq" v-html="l" />
            <q-tooltip max-width="380px" :delay="400" anchor="bottom middle" self="top middle">
              <div class="tip-title">{{ c.title }}</div>
              <div v-for="(p, i) in c.tip" :key="i" class="tip-par" v-html="p" />
            </q-tooltip>
          </div>

          <!-- ============== parameter fields, each next to its card ============== -->
          <!-- anti-curl -->
          <div class="field" :style="pos(378, 194, 108)">
            <q-input v-model.number="form.kappa" type="number" step="0.01" dense outlined label="κ" hide-bottom-space
                     :class="{ edited: dirty.kappa }" @update:model-value="dirty.kappa = true" @blur="send('kappa')" @keyup.enter="send('kappa')">
              <q-tooltip max-width="340px">
                Anti-curl strength κ: how much force, in units of full scale per unit of position, is pushed
                perpendicular to the position vector. It counteracts a swirling (curl) force on the particle.
                The sign sets the sense of rotation it opposes. 0 = off, range ±32.
              </q-tooltip>
            </q-input>
          </div>

          <!-- gain -->
          <div class="field" :style="pos(300, 294, 130)">
            <q-input v-model.number="form.gain" type="number" step="0.01" dense outlined label="gain" hide-bottom-space
                     :class="{ edited: dirty.gain }" @update:model-value="dirty.gain = true" @blur="send('gain')" @keyup.enter="send('gain')">
              <q-tooltip max-width="340px">
                Velocity gain g: output (fraction of the DAC range) per unit of the velocity input (fraction of full
                scale), so it is dimensionless. Positive = damping, negative = anti-damping (the particle is
                driven). Range ±32. With radial feedback on, this is the gain at the radius setpoint.
              </q-tooltip>
            </q-input>
          </div>
          <div class="chip" :class="{ on: status.sat_f }" :style="pos(440, 302)">
            overflow
            <q-tooltip max-width="320px">
              Sticky flag: the sum g·v + κ·p overflowed its range at some point since the flags were last
              cleared (the result is clamped, not wrapped). Lower the gain, or the input amplitude.
            </q-tooltip>
          </div>

          <!-- rotation -->
          <div class="field" :style="pos(300, 334, 130)">
            <q-input v-model.number="form.theta" type="number" step="0.5" dense outlined label="θ" suffix="deg" hide-bottom-space
                     :class="{ edited: dirty.theta }" @update:model-value="dirty.theta = true" @blur="send('theta')" @keyup.enter="send('theta')">
              <q-tooltip max-width="340px">
                Angle between the detector axes and the electrode axes: the force vector is rotated by this
                angle (counter-clockwise for positive values) before it goes to the DAC outputs. Typically
                about 10° on the first setup. 0 = no rotation.
              </q-tooltip>
            </q-input>
          </div>
          <div class="field ro" :style="pos(300, 376, 130)">
            <q-input :model-value="thetaRad" dense outlined readonly label="θ" suffix="rad" hide-bottom-space>
              <q-tooltip max-width="300px">The same angle in radians (read only). The board computes cos θ and sin θ from it.</q-tooltip>
            </q-input>
          </div>

          <!-- limiter -->
          <div class="field" :style="pos(300, 452, 130)">
            <q-input v-model.number="form.limX" type="number" step="0.01" min="0" max="1" dense outlined label="limit x" suffix="V" hide-bottom-space
                     :class="{ edited: dirty.limX }" @update:model-value="dirty.limX = true" @blur="send('limX')" @keyup.enter="send('limX')">
              <q-tooltip max-width="340px">
                Largest output voltage on the x electrode, ± this value at the DAC (the DAC itself reaches ±1 V).
              </q-tooltip>
            </q-input>
          </div>
          <div class="chip" :class="{ on: status.lim_x }" :style="pos(440, 460)">
            clipped
            <q-tooltip max-width="320px">Sticky flag: the x output reached its limit at some point since the flags were last cleared.</q-tooltip>
          </div>
          <div class="field" :style="pos(300, 492, 130)">
            <q-input v-model.number="form.limY" type="number" step="0.01" min="0" max="1" dense outlined label="limit y" suffix="V" hide-bottom-space
                     :class="{ edited: dirty.limY }" @update:model-value="dirty.limY = true" @blur="send('limY')" @keyup.enter="send('limY')">
              <q-tooltip max-width="340px">Largest output voltage on the y electrode, see limit x.</q-tooltip>
            </q-input>
          </div>
          <div class="chip" :class="{ on: status.lim_y }" :style="pos(440, 500)">
            clipped
            <q-tooltip max-width="320px">Sticky flag: the y output reached its limit at some point since the flags were last cleared.</q-tooltip>
          </div>
          <div class="field" :style="pos(296, 534)">
            <q-btn label="Clear flags" icon="flag" dense flat no-caps size="sm" @click="clearFlags">
              <q-tooltip max-width="300px">Clears the four sticky flags (clipped x / y, overflow, ĝ range) so that the next event shows up again.</q-tooltip>
            </q-btn>
          </div>

          <!-- radial feedback: switch + low-pass / alpha / rho_s, two columns -->
          <div class="field switch" :style="pos(585, 216, 130)">
            <q-toggle :model-value="radialOn" label="enabled" dense size="sm" @update:model-value="setRadialEnable">
              <q-tooltip max-width="320px">
                Radial feedback on: the gain ĝ is raised or lowered with the squared orbit radius, around its setpoint.
                Off: ĝ is just the gain of the gain card and the radial path is ignored.
              </q-tooltip>
            </q-toggle>
          </div>
          <div class="field" :class="{ inactive: !radialOn }" :style="pos(725, 212, 130)">
            <q-input v-model.number="form.tau" type="number" step="1" min="0.5" max="500" dense outlined label="low-pass τ" suffix="µs" hide-bottom-space
                     :class="{ edited: dirty.tau }" @update:model-value="dirty.tau = true" @blur="send('tau')" @keyup.enter="send('tau')">
              <q-tooltip max-width="360px">
                Time constant of the filter that smooths ρ² before it is used. The squared radius of an orbit
                ripples at twice the oscillation frequency; τ should be much longer than that period but much
                shorter than the time over which the amplitude changes. Range 0.5 to 500 µs.
                Corner frequency here: {{ cornerText }}.
              </q-tooltip>
            </q-input>
          </div>
          <div class="field" :class="{ inactive: !radialOn }" :style="pos(585, 254, 130)">
            <q-input v-model.number="form.alpha" type="number" step="0.05" dense outlined label="α" hide-bottom-space
                     :class="{ edited: dirty.alpha }" @update:model-value="dirty.alpha = true" @blur="send('alpha')" @keyup.enter="send('alpha')">
              <q-tooltip max-width="360px">
                Strength of the radial feedback, in the units of the gain: the gain ĝ is raised by α when
                the squared radius is twice its setpoint, and lowered by α when the radius is zero.
                Too large a value makes the radial loop unstable. The board stores α/ρ<sub>s</sub>² (right),
                which must stay below ±16: with the present setpoint, |α| &lt; {{ alphaMax }}.
              </q-tooltip>
            </q-input>
          </div>
          <div class="field ro" :class="{ inactive: !radialOn }" :style="pos(725, 254, 130)">
            <q-input :model-value="alphaRegText" dense outlined readonly label="α / ρₛ²" hide-bottom-space>
              <q-tooltip max-width="340px">What the board really stores for α (read only). The register covers ±16; a bigger value is refused.</q-tooltip>
            </q-input>
          </div>
          <div class="field" :class="{ inactive: !radialOn }" :style="pos(585, 296, 130)">
            <q-input v-model.number="form.rhoPct" type="number" step="0.5" min="0" dense outlined label="ρₛ" suffix="% FS" hide-bottom-space
                     :class="{ edited: dirty.rhoPct }" @update:model-value="dirty.rhoPct = true" @blur="send('rhoPct')" @keyup.enter="send('rhoPct')">
              <q-tooltip max-width="360px">
                Radius setpoint ρₛ: the orbit radius at which the gain is exactly the gain of the gain card, in
                percent of full scale. Below it ĝ drops, above it ĝ rises (for positive α). The detector noise
                adds an offset to the measured radius, so rather than computing it, let the particle sit at the
                radius you want and press "Use measured ρ" below.
              </q-tooltip>
            </q-input>
          </div>
          <div class="field ro" :class="{ inactive: !radialOn }" :style="pos(725, 296, 130)">
            <q-input :model-value="rhoSetSq" dense outlined readonly label="ρₛ²" suffix="FS²" hide-bottom-space>
              <q-tooltip max-width="320px">
                The setpoint squared (read only), in units of full scale squared: the value ρ² is compared with.
                Full scale is 1, so 15 % FS gives 0.0225.
              </q-tooltip>
            </q-input>
          </div>
          <div class="live" :class="{ inactive: !radialOn }" :style="pos(585, 346, 270)">
            <div class="live-row">
              ρ now: <b>{{ rhoNowPct }}</b> &nbsp;·&nbsp; ĝ now ≈ <b>{{ gEffText }}</b>
              <q-tooltip max-width="340px">
                ρ is the radius the radial feedback sees right now: square root of the low-passed ρ², in percent of
                full scale (updated about once a second). ĝ is the effective gain this moment, calculated from it:
                gain + α·(ρ² − ρₛ²)/ρₛ² (an estimate, not read from the board).
              </q-tooltip>
            </div>
            <div class="live-row">
              <q-btn label="Use measured ρ" dense flat no-caps size="sm" icon="my_location" @click="useMeasuredRho">
                <q-tooltip max-width="320px">Sets the radius setpoint ρₛ to the radius measured right now.</q-tooltip>
              </q-btn>
              <span class="chip inline" :class="{ on: status.sat_geff }">
                ĝ range
                <q-tooltip max-width="320px">
                  Sticky flag: the effective gain ĝ ran into the end of its range (±32) at some point since
                  the flags were last cleared. α is too large for the orbits that occur.
                </q-tooltip>
              </span>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, reactive, ref } from "vue";
import { Notify } from "quasar";
import { api } from "../../api";

// ---- drawing: design space and geometry ------------------------------------------------------
const DW = 880;
const BOX_TOP = 31;                // the module box; the diamonds sit on its top and bottom edge
const BOX_BOTTOM = 600;
const DH = BOX_BOTTOM + 31;
const NODE_W = 76;
const NODE_H = 54;
const pos = (x, y, w) => ({ left: x + "px", top: y + "px", ...(w ? { width: w + "px" } : {}) });

const NODES = [
  { id: "vx", x: 115, y: BOX_TOP, kind: "in", html: "v<sub>x</sub>",
    tip: "Velocity input x: the particle's velocity along detector axis x, as a fraction of full scale. Usually the output of the differentiator (or a delay/difference filter), routed here in the Router tab." },
  { id: "vy", x: 205, y: BOX_TOP, kind: "in", html: "v<sub>y</sub>",
    tip: "Velocity input y, see v<sub>x</sub>." },
  { id: "px", x: 505, y: BOX_TOP, kind: "in", html: "p<sub>x</sub>",
    tip: "Position input x: the particle's position along detector axis x, as a fraction of full scale (usually the linearizer output). Used for the anti-curl term and for the radius." },
  { id: "py", x: 625, y: BOX_TOP, kind: "in", html: "p<sub>y</sub>",
    tip: "Position input y, see p<sub>x</sub>." },
  { id: "fx", x: 115, y: BOX_BOTTOM, kind: "out", html: "F<sub>x</sub>",
    tip: "Force output x, goes to a DAC channel (route it in the Router tab). Latency from the velocity input: 7 clocks = 56 ns." },
  { id: "fy", x: 205, y: BOX_BOTTOM, kind: "out", html: "F<sub>y</sub>",
    tip: "Force output y, see F<sub>x</sub>." },
];

const CARDS = [
  {
    id: "anticurl", title: "anti-curl", x: 335, y: 100, w: 150, h: 84,
    lines: ["c<sub>x</sub> = κ · p<sub>y</sub>", "c<sub>y</sub> = −κ · p<sub>x</sub>"],
    tip: [
      "A force perpendicular to the position vector, proportional to the distance from the centre.",
      "A particle pushed by a swirling (curl) force would orbit and gain energy; this term pushes against the swirl. It uses the raw positions, not the velocities, so it does not need the filters.",
      "κ = 0 switches it off (it was not used in the first experiment).",
    ],
  },
  {
    id: "radial", title: "radial feedback", titleRight: true, x: 585, y: 100, w: 270, h: 102,
    lines: ["ρ² = lowpass(p<sub>x</sub>² + p<sub>y</sub>²)", "corr = α · (ρ² − ρ<sub>s</sub>²) / ρ<sub>s</sub>²", "ĝ = gain + corr"],
    tip: [
      "Makes the damping depend on the amplitude: a large orbit is damped harder than a small one (for positive α), which pulls the radius towards the setpoint ρ<sub>s</sub>.",
      "ρ² is the squared distance from the centre, smoothed by a low-pass; the correction is relative to the setpoint, so α is a gain change, in the unit of the gain.",
      "The radial path is slower than the force path (it is not delay-matched) and is only meant for amplitude changes much slower than the low-pass τ.",
    ],
  },
  {
    id: "gain", title: "gain", x: 45, y: 210, w: 230, h: 78,
    lines: ["f<sub>x</sub> = ĝ · v<sub>x</sub> + c<sub>x</sub>", "f<sub>y</sub> = ĝ · v<sub>y</sub> + c<sub>y</sub>"],
    tip: [
      "The damping force itself: the velocity times the (effective) gain ĝ, plus the anti-curl term.",
      "With radial feedback off, ĝ is the gain set next to this card. With it on, the radial card adds its correction.",
      "The result is in fractions of the DAC range before the rotation and the limiter.",
    ],
  },
  {
    id: "rot", title: "R(θ)", x: 45, y: 330, w: 230, h: 78,
    lines: ["f′<sub>x</sub> = cos θ · f<sub>x</sub> − sin θ · f<sub>y</sub>", "f′<sub>y</sub> = sin θ · f<sub>x</sub> + cos θ · f<sub>y</sub>"],
    tip: [
      "Turns the force from the detector's axes to the electrodes' axes. The two are not exactly aligned in the setup, so the force has to be rotated by the angle between them.",
      "θ = 0 passes the force through unchanged.",
    ],
  },
  {
    id: "limit", title: "limiter", x: 45, y: 450, w: 230, h: 78,
    lines: ["F<sub>x</sub> = clip(f′<sub>x</sub>, ± limit<sub>x</sub>)", "F<sub>y</sub> = clip(f′<sub>y</sub>, ± limit<sub>y</sub>)"],
    tip: [
      "The last stage before the DACs: each axis is clipped to ± its limit, which protects the electrodes and the amplifier.",
      "The force output switch above must be on as well for anything to come out.",
      "Whenever a limit is reached, a sticky flag is set (it stays set until you clear it).",
    ],
  },
];

// Symmetric pairs: vx/vy mirror about x = 160 (the axis of the left column), Fx/Fy likewise, and
// px/py mirror about x = 565 (the middle between the anti-curl and the radial card; their titles mirror too), so that
// px -> anti-curl mirrors py -> radial and px -> radial mirrors py -> anti-curl. The px/py arrows are straight; the others start and end vertically.
const ARROWS = [
  { id: "vx", d: "M115 60 C115 130 145 150 145 207" },
  { id: "vy", d: "M205 60 C205 130 175 150 175 207" },
  { id: "px-a", d: "M505 60 L420 96", kappa: true },
  { id: "py-a", d: "M625 60 L470 96", kappa: true },
  { id: "px-r", d: "M505 60 L660 96", radial: true },
  { id: "py-r", d: "M625 60 L710 96", radial: true },
  { id: "ac-g", d: "M352 186 C352 215 320 232 278 232", kappa: true },
  { id: "r-g", d: "M585 196 C545 196 510 270 278 262", radial: true },
  { id: "g-r", d: "M160 290 L160 327" },
  { id: "r-l", d: "M160 410 L160 447" },
  { id: "l-fx", d: "M145 530 C145 552 115 544 115 570" },
  { id: "l-fy", d: "M175 530 C175 552 205 544 205 570" },
];

// ---- state --------------------------------------------------------------------------------------
const enable = ref(false);
const radialOn = ref(false);
const form = reactive({ gain: 0, kappa: 0, theta: 0, limX: 0, limY: 0, alpha: 0, tau: 4, rhoPct: 10 });
const dirty = reactive({});            // a field was typed into and not sent yet
const status = reactive({ lim_x: false, lim_y: false, sat_f: false, sat_geff: false, rho_ro: 0, rho2_ro: 0 });
const error = ref("");

const round = (v, d = 6) => (Number.isFinite(v) ? Math.round(v * 10 ** d) / 10 ** d : v);

// A field that is being typed into (dirty, not sent yet) is left alone, so the periodic read-back of the
// board never overwrites an edit in progress; `force` (after a failed edit) puts the board's value back.
function put(key, value, force) {
  if (force || !dirty[key]) {
    form[key] = value;
    dirty[key] = false;
  }
}
function takeForce(c, force = false) {
  enable.value = !!c.enable;
  // shown to a few digits only: the registers quantise (gain 2.4e-4, angle via cos/sin, limit 3e-5)
  put("gain", round(c.gain, 3), force);
  put("kappa", round(c.kappa, 3), force);
  put("theta", round(c.rotation_deg, 2), force);
  put("limX", round(c.limit_x, 3), force);
  put("limY", round(c.limit_y, 3), force);
}
function takeRadial(c, force = false) {
  radialOn.value = !!c.radial_enable;
  put("alpha", round(c.alpha, 3), force);
  put("tau", Number.isFinite(c.lp_tau_us) ? round(c.lp_tau_us, 2) : 500, force);
  put("rhoPct", round(c.rho_set * 100, 3), force);
}
function takeStatus(s) {
  Object.assign(status, { lim_x: !!s.lim_x, lim_y: !!s.lim_y, sat_f: !!s.sat_f, sat_geff: !!s.sat_geff, rho_ro: s.rho_ro, rho2_ro: s.rho2_ro });
}

// the diagram is taller than the window, so the message in the header alone could go unseen
function fail(message) {
  error.value = message;
  Notify.create({ type: "negative", message, timeout: 6000, position: "top" });
}

// a failed edit reads the board back (the field returns to what the board has) but keeps its message
async function refreshConfig(keepError = false) {
  try {
    const [f, r] = await Promise.all([api.get("/api/damper/force"), api.get("/api/damper/radial")]);
    takeForce(f, keepError);
    takeRadial(r, keepError);
    if (!keepError) error.value = "";
  } catch (e) {
    fail(e.message);
  }
}
async function pollConfig() {
  try {
    const [f, r] = await Promise.all([api.get("/api/damper/force"), api.get("/api/damper/radial")]);
    takeForce(f);
    takeRadial(r);
  } catch {
    // refreshStatus already reports an unreachable board once a second
  }
}
async function refreshStatus() {
  try {
    takeStatus(await api.get("/api/damper/status"));
    if (error.value.startsWith("status:")) error.value = "";
  } catch (e) {
    error.value = `status: ${e.message}`;     // polled every second: a line in the header, no pop-up each time
  }
}
const refreshAll = () => Promise.all([refreshConfig(), refreshStatus()]);

// each field -> the call that applies it
const SENDERS = {
  gain: () => ["/api/damper/force", { gain: Number(form.gain) }],
  kappa: () => ["/api/damper/force", { kappa: Number(form.kappa) }],
  theta: () => ["/api/damper/force", { rotation_deg: Number(form.theta) }],
  limX: () => ["/api/damper/force", { limit_x: Number(form.limX) }],
  limY: () => ["/api/damper/force", { limit_y: Number(form.limY) }],
  alpha: () => ["/api/damper/radial", { alpha: Number(form.alpha) }],
  tau: () => ["/api/damper/radial", { lp_tau_us: Number(form.tau) }],
  rhoPct: () => ["/api/damper/radial", { rho_set: Number(form.rhoPct) / 100 }],
};
async function send(key) {
  if (!dirty[key]) return;          // blur after Enter, or focus passing through: nothing was edited
  dirty[key] = false;
  try {
    const [path, body] = SENDERS[key]();
    if (Object.values(body).some((v) => !Number.isFinite(v))) throw new Error("not a number");
    const res = await api.post(path, body);
    path.endsWith("force") ? takeForce(res) : takeRadial(res);
    dirty[key] = false;
    // alpha is stored relative to the setpoint, so the board rescales it when the setpoint moves
    if (key === "rhoPct") await refreshConfig();
    error.value = "";
  } catch (e) {
    fail(`${key}: ${e.message}`);
    await refreshConfig(true);
  }
}
async function setEnable(on) {
  try {
    takeForce(await api.post("/api/damper/force", { enable: !!on }));
    error.value = "";
  } catch (e) {
    fail(e.message);
    await refreshConfig(true);
  }
}
async function setRadialEnable(on) {
  try {
    takeRadial(await api.post("/api/damper/radial", { radial_enable: !!on }));
    error.value = "";
  } catch (e) {
    fail(e.message);
    await refreshConfig(true);
  }
}
async function applyDefaults() {
  try {
    takeForce(await api.post("/api/damper/defaults"), true);
    error.value = "";
  } catch (e) {
    fail(e.message);
  }
}
async function clearFlags() {
  try {
    takeStatus(await api.post("/api/damper/clear-flags"));
  } catch (e) {
    fail(e.message);
  }
}
async function useMeasuredRho() {
  await refreshStatus();
  if (!(status.rho_ro > 0)) {
    fail("the measured radius is 0 (no signal on the position inputs?)");
    return;
  }
  form.rhoPct = round(status.rho_ro * 100, 4);
  dirty.rhoPct = true;
  await send("rhoPct");
}

// a path that does nothing is drawn like a disabled one: no radial feedback, or kappa = 0 (no anti-curl)
const kappaOn = computed(() => Number(form.kappa) !== 0);
const cardOff = (c) => (c.id === "radial" && !radialOn.value) || (c.id === "anticurl" && !kappaOn.value);

// ---- derived read-only values -----------------------------------------------------------------------
const thetaRad = computed(() => String(round((Number(form.theta) * Math.PI) / 180, 5)));
const rhoSet = computed(() => Number(form.rhoPct) / 100);
const rhoSetSq = computed(() => String(round(rhoSet.value ** 2, 5)));
const alphaRegText = computed(() => {
  const r = rhoSet.value > 0 ? Number(form.alpha) / rhoSet.value ** 2 : NaN;
  return Number.isFinite(r) ? String(round(r, 4)) : "–";
});
const alphaMax = computed(() => String(round(16 * rhoSet.value ** 2, 3)));
const cornerText = computed(() => {
  const f = 1 / (2 * Math.PI * Number(form.tau) * 1e-6);
  return Number.isFinite(f) ? (f >= 1e3 ? `${(f / 1e3).toPrecision(3)} kHz` : `${f.toPrecision(3)} Hz`) : "–";
});
const rhoNowPct = computed(() => `${(status.rho_ro * 100).toFixed(2)} % FS`);
const gEffText = computed(() => {
  if (!radialOn.value) return `${round(Number(form.gain), 4)} (off)`;
  if (!(rhoSet.value > 0)) return "–";
  const g = Number(form.gain) + (Number(form.alpha) * (status.rho2_ro - rhoSet.value ** 2)) / rhoSet.value ** 2;
  return String(round(g, 4));
});

const summary = computed(() => {
  const parts = [];
  const g = Number(form.gain);
  parts.push(g === 0 ? "gain 0 (no velocity force)" : `${g > 0 ? "damping" : "anti-damping"} with gain ${round(g, 4)}`);
  if (Number(form.kappa) !== 0) parts.push(`anti-curl κ = ${round(Number(form.kappa), 4)}`);
  if (radialOn.value) parts.push(`radial feedback α = ${round(Number(form.alpha), 4)} around ρ = ${round(Number(form.rhoPct), 3)} % FS`);
  if (Number(form.theta) !== 0) parts.push(`rotated by ${round(Number(form.theta), 3)}°`);
  parts.push(`clipped at ±${round(Number(form.limX), 4)} V (x), ±${round(Number(form.limY), 4)} V (y)`);
  return parts.join(", ") + ".";
});
const warnings = computed(() => {
  const w = [];
  if (enable.value && Number(form.limX) === 0 && Number(form.limY) === 0)
    w.push({ short: "Both limits are 0", long: "Output is on, but both limits are 0: the force is clipped to zero." });
  if (enable.value && Number(form.gain) === 0 && Number(form.kappa) === 0 && !(radialOn.value && Number(form.alpha) !== 0))
    w.push({ short: "Gain, κ and α are 0", long: "Output is on, but gain, κ and α are all 0: there is nothing to output." });
  if (enable.value && Number(form.gain) < 0)
    w.push({ short: "Negative gain: anti-damping", long: "Negative gain: this drives the particle instead of damping it." });
  return w;
});
// the header line: short, and it never wraps (full text in its tooltip)
const headline = computed(() => {
  if (error.value) return { text: error.value, cls: "text-negative" };
  if (warnings.value.length) return { text: `⚠ ${warnings.value[0].short}`, cls: "text-warning" };
  const bits = [`gain ${round(Number(form.gain), 3)}`];
  if (Number(form.kappa) !== 0) bits.push(`κ ${round(Number(form.kappa), 3)}`);
  if (radialOn.value) bits.push("radial on");
  if (Number(form.theta) !== 0) bits.push(`θ ${round(Number(form.theta), 2)}°`);
  bits.push(`limits ±${round(Number(form.limX), 2)} / ±${round(Number(form.limY), 2)} V`);
  return { text: bits.join(" · "), cls: "text-grey" };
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
  // the status and (so edits made elsewhere, e.g. in the generated fields, show up here) the settings
  timer = setInterval(() => { refreshStatus(); pollConfig(); }, 1000);
}
function stopPolling() {
  if (timer) clearInterval(timer);
  timer = null;
}
onMounted(() => {
  fit();
  ro = new ResizeObserver(fit);
  ro.observe(host.value);
  refreshAll();
  startPolling();
});
onActivated(() => {
  refreshAll();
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
.damper-tab { max-width: 1300px; }
.canvas-host { width: 100%; }
.canvas-sizer { margin: 0 auto; }
.canvas {
  position: relative;
  transform-origin: 0 0;
  color: rgba(255, 255, 255, 0.85);
}
.box {
  position: absolute; left: 0; width: 100%;
  box-sizing: border-box;
  border-radius: 20px;
  background: rgba(130, 140, 155, 0.16);
  border: 2px solid rgba(255, 255, 255, 0.22);
}
.arrows { position: absolute; left: 0; top: 0; pointer-events: none; color: rgba(255, 255, 255, 0.8); }
.arrows .inactive { opacity: 0.25; }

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

.field { position: absolute; z-index: 3; font-size: 13px; }
.field :deep(.q-field--dense .q-field__control),
.field :deep(.q-field--dense .q-field__marginal) { height: 34px; }
.field :deep(.q-field__native) { font-size: 13px; padding-top: 12px; padding-bottom: 0; min-height: 0; }
.field :deep(.q-field__control) { background: rgba(20, 28, 40, 0.75); padding: 0 8px; }
.field :deep(.q-field__label) { font-size: 13px; top: 8px; }
.field :deep(.q-field--float .q-field__label) { transform: translateY(-40%) scale(0.8); }
.field :deep(.q-field__suffix) { font-size: 11px; padding-top: 12px; }
.field.ro :deep(.q-field__control) { background: rgba(90, 95, 105, 0.45); }
.field.ro :deep(input) { opacity: 0.75; }
.field .edited :deep(.q-field__control) { box-shadow: 0 0 0 1px #ffa726; }
.field.switch { height: 34px; display: flex; align-items: center; }

.chip {
  position: absolute; z-index: 3;
  padding: 0 9px; border-radius: 10px; font-size: 11px; line-height: 18px;
  border: 1px solid rgba(255, 255, 255, 0.3); color: rgba(255, 255, 255, 0.45); cursor: help;
}
.chip.on { background: #c62828; border-color: #ef5350; color: #fff; }
.chip.inline { position: static; display: inline-block; margin-left: 8px; }

.live { position: absolute; z-index: 3; font-size: 13px; line-height: 1.6; }
.live-row { cursor: help; }

.headline { min-width: 0; }
.tip-title { font-weight: 600; margin-bottom: 4px; }
.tip-par + .tip-par { margin-top: 4px; }
</style>
