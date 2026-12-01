/**
 * Power spectral density of a block of samples, for the Scope tab's spectrum view - all in the browser, from the
 * frames the live preview already receives (4096 samples per channel).
 *
 * psdOneSided: Hann window, mean removed, radix-2 FFT, one-sided density in (unit)^2 / Hz, scaled so that the sum
 * of psd * df over all bins is the variance of the (mean-free) signal - the density of white noise of standard
 * deviation s sampled at fs is 2 s^2 / fs. Block lengths that are not a power of two use the first 2^k samples.
 * averagePsd: running average of successive frames' spectra (independent blocks, so the variance of the estimate
 * falls like 1/n), with a window of `n` frames: the first n frames are a plain mean, after that exponential.
 */

const windowCache = new Map();

/** Hann window of length n (periodic form, as used for spectral estimation) and its sums. */
function hannWindow(n) {
  let w = windowCache.get(n);
  if (!w) {
    const values = new Float64Array(n);
    let sum = 0;
    let sumSq = 0;
    for (let i = 0; i < n; i++) {
      values[i] = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / n);
      sum += values[i];
      sumSq += values[i] * values[i];
    }
    w = { values, sum, sumSq };
    windowCache.set(n, w);
  }
  return w;
}

/** In-place iterative radix-2 FFT; re and im have the same power-of-two length. */
function fft(re, im) {
  const n = re.length;
  for (let i = 1, j = 0; i < n; i++) {           // bit-reversal permutation
    let bit = n >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) {
      [re[i], re[j]] = [re[j], re[i]];
      [im[i], im[j]] = [im[j], im[i]];
    }
  }
  for (let len = 2; len <= n; len <<= 1) {
    const ang = (-2 * Math.PI) / len;
    const wRe = Math.cos(ang);
    const wIm = Math.sin(ang);
    for (let i = 0; i < n; i += len) {
      let curRe = 1;
      let curIm = 0;
      for (let k = 0; k < len / 2; k++) {
        const a = i + k;
        const b = i + k + len / 2;
        const tRe = re[b] * curRe - im[b] * curIm;
        const tIm = re[b] * curIm + im[b] * curRe;
        re[b] = re[a] - tRe;
        im[b] = im[a] - tIm;
        re[a] += tRe;
        im[a] += tIm;
        const nextRe = curRe * wRe - curIm * wIm;
        curIm = curRe * wIm + curIm * wRe;
        curRe = nextRe;
      }
    }
  }
}

/**
 * @param {ArrayLike<number>} samples  the block (any unit)
 * @param {number} fs                  sampling rate in Hz
 * @returns {{freqs: number[], psd: number[], n: number, df: number, enbw: number}}
 *   freqs/psd: bins 0 .. n/2 (DC is bin 0, ~0 because the mean is removed); df: bin spacing in Hz;
 *   enbw: equivalent noise bandwidth of the window in Hz (1.5 df for Hann).
 */
export function psdOneSided(samples, fs) {
  let n = 1;
  while (n * 2 <= samples.length) n *= 2;
  const w = hannWindow(n);
  let mean = 0;
  for (let i = 0; i < n; i++) mean += samples[i];
  mean /= n;
  const re = new Float64Array(n);
  const im = new Float64Array(n);
  for (let i = 0; i < n; i++) re[i] = (samples[i] - mean) * w.values[i];
  fft(re, im);

  const bins = n / 2 + 1;
  const scale = 1 / (fs * w.sumSq);
  const freqs = new Array(bins);
  const psd = new Array(bins);
  for (let k = 0; k < bins; k++) {
    let p = (re[k] * re[k] + im[k] * im[k]) * scale;
    if (k !== 0 && k !== n / 2) p *= 2;          // one-sided: the negative frequencies fold in
    freqs[k] = (k * fs) / n;
    psd[k] = p;
  }
  return { freqs, psd, n, df: fs / n, enbw: (fs * w.sumSq) / (w.sum * w.sum) };
}

/**
 * Next running average: `previous` is {psd, count} or null (or of another length: start again), `next` the new
 * spectrum's psd array, `window` the number of frames to average over.
 */
export function averagePsd(previous, next, window) {
  if (!previous || previous.psd.length !== next.length) return { psd: next.slice(), count: 1 };
  const count = Math.min(previous.count + 1, Math.max(1, window));
  const a = 1 / count;
  const psd = previous.psd.map((old, i) => old * (1 - a) + next[i] * a);
  return { psd, count };
}
