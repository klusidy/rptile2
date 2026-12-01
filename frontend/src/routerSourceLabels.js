import { manifestSourceCaption } from "./composables/useBuild";

// Shared router_source enum -> human-friendly display label, so the same
// naming shows up wherever a router source needs a short caption (Scope
// tab's channel legend/trigger rows/long-capture checkboxes today - see
// ScopeTab.vue). Kept as one source of truth rather than duplicated
// per-component, and separate from RouterTab.vue's own TOPOLOGY port
// labels (those label ports on the router graph itself, not "what source
// feeds this scope channel" - different purpose, same underlying enum).
// The sources of the tile modules (linearizer, damper, ...) are not listed here: their captions come
// from the build's manifest (router.blocks[].outputs[].caption), see useBuild.js.
export const ROUTER_SOURCE_LABELS = {
  none: "unrouted",
  asg_a: "ASG A",
  asg_b: "ASG B",
  io_adc_a: "IN1",
  io_adc_b: "IN2",
  filt_out0: "Filter #0 (biquad)",
  filt_out1: "Filter #1 (biquad)",
  filt_out2: "Filter #2 (ring buffer)",
  filt_out3: "Filter #3 (ring buffer)",
};

export function sourceLabel(name) {
  return ROUTER_SOURCE_LABELS[name] ?? manifestSourceCaption(name) ?? name ?? "unrouted";
}
