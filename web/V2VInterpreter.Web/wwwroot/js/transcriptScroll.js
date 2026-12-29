// Smart auto-scroll for the flowing paragraph transcript (vanilla ES module).
const states = new WeakMap();
const atEdge = (el, newest) => newest ? el.scrollTop < 48 : el.scrollHeight - el.scrollTop - el.clientHeight < 48;
const edgeTop = (el, newest) => (newest ? 0 : el.scrollHeight);
export function attach(el, ref, newestFirst = true) {
    if (!el) return;
    const existing = states.get(el);
    if (existing) { existing.ref = ref; existing.newest = Boolean(newestFirst); return; }
    const state = { ref, pinned: true, newest: Boolean(newestFirst) };
    state.onScroll = () => {
        const pinned = atEdge(el, state.newest);
        if (pinned === state.pinned) return;
        state.pinned = pinned;
        try { ref.invokeMethodAsync("OnPinnedChanged", pinned).catch(() => {}); } catch { /* circuit gone */ }
    };
    el.addEventListener("scroll", state.onScroll, { passive: true });
    states.set(el, state);
}
export function scrollIfPinned(el, newestFirst = true) {
    const state = states.get(el);
    if (!state) return;
    state.newest = Boolean(newestFirst);
    if (state.pinned) el.scrollTo({ top: edgeTop(el, state.newest), behavior: "smooth" });
}
export function scrollToEdge(el, newestFirst = true) {
    const state = states.get(el);
    if (state) { state.newest = Boolean(newestFirst); state.pinned = true; }
    el.scrollTo({ top: edgeTop(el, Boolean(newestFirst)), behavior: "smooth" });
}
export function scrollToBottom(el) { scrollToEdge(el, false); }
export function detach(el) {
    const state = states.get(el);
    if (!state) return;
    el.removeEventListener("scroll", state.onScroll);
    states.delete(el);
}
