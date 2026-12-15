// Smart auto-scroll for the flowing paragraph transcript (vanilla ES module).
const states = new WeakMap();
export function attach(el, ref) {
    if (!el) return;
    const existing = states.get(el);
    if (existing) { existing.ref = ref; return; }
    const state = { ref, pinned: true };
    state.onScroll = () => {
        const pinned = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
        if (pinned === state.pinned) return;
        state.pinned = pinned;
        try { ref.invokeMethodAsync("OnPinnedChanged", pinned).catch(() => {}); } catch { /* circuit gone */ }
    };
    el.addEventListener("scroll", state.onScroll, { passive: true });
    states.set(el, state);
}
export function scrollIfPinned(el) {
    const state = states.get(el);
    if (state?.pinned) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
}
export function scrollToBottom(el) {
    const state = states.get(el);
    if (state) state.pinned = true;
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
}
export function detach(el) {
    const state = states.get(el);
    if (!state) return;
    el.removeEventListener("scroll", state.onScroll);
    states.delete(el);
}
