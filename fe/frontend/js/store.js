// Minimal observable store holding the latest backend snapshot and logs.
export function createStore() {
  const state = { snapshot: null, logs: [], connection: "connecting", ui: { toastSeq: 0 } };
  const listeners = new Set();

  function emit(kind, payload) {
    for (const fn of listeners) {
      try {
        fn(kind, payload);
      } catch (err) {
        console.error("store listener error", err);
      }
    }
  }

  return {
    get state() {
      return state;
    },
    subscribe(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    setState(snapshot) {
      state.snapshot = snapshot;
      if (snapshot && Array.isArray(snapshot.logs) && state.logs.length === 0) {
        state.logs = snapshot.logs.slice(-400);
      }
      if (state.connection !== "online") {
        state.connection = "online";
        emit("connection", state.connection);
      }
      emit("state", snapshot);
    },
    addLog(entry) {
      if (!entry) return;
      const last = state.logs[state.logs.length - 1];
      if (last && last.id === entry.id) return;
      state.logs.push(entry);
      if (state.logs.length > 600) state.logs.splice(0, state.logs.length - 600);
      emit("log", entry);
    },
    setConnection(conn) {
      state.connection = conn;
      emit("connection", conn);
    },
  };
}
