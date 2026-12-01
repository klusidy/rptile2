/**
 * Thin fetch wrapper around the board service's own API - always relative
 * paths (never a hardcoded host), so the exact same code works both in
 * production (served same-origin by FastAPI's StaticFiles mount) and in
 * local dev (proxied by vite.config.js's server.proxy to a locally-run
 * `uvicorn main:app --reload`). Every call surfaces a plain Error with the
 * backend's own `detail` message on non-2xx (including the 503s hardware
 * calls correctly return off-board, and 400s from bad input) - callers
 * decide how to show that, this module doesn't know about the UI.
 */

async function request(method, path, body) {
  // FormData (file uploads - see api.postForm) must NOT get a manual
  // Content-Type or JSON.stringify: fetch sets its own multipart boundary
  // header from the FormData instance itself.
  const isFormData = body instanceof FormData;
  const res = await fetch(path, {
    method,
    headers: body !== undefined && !isFormData ? { "Content-Type": "application/json" } : undefined,
    body: body === undefined ? undefined : isFormData ? body : JSON.stringify(body),
  });
  let data = null;
  try {
    data = await res.json();
  } catch {
    // empty/non-JSON body - fine for some responses, error path below
    // still has res.statusText to fall back on.
  }
  if (!res.ok) {
    const detail = data && data.detail ? data.detail : res.statusText;
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return data;
}

export const api = {
  get: (path) => request("GET", path),
  post: (path, body) => request("POST", path, body ?? {}),
  postForm: (path, formData) => request("POST", path, formData),
  put: (path, body) => request("PUT", path, body ?? {}),
  del: (path) => request("DELETE", path),
};
