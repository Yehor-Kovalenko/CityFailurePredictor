import { useCallback, useEffect, useState } from "react";
import { isNetworkError } from "../offline/network";
import { getErrorMessage } from "../utils/errors";

export type RemoteStatus = "idle" | "loading" | "ready" | "error" | "offline";

export interface RemoteData<T> {
  status: RemoteStatus;
  data: T | null;
  error: string | null;
  reload: () => void;
}

interface State<T> {
  key: string | null;
  status: RemoteStatus;
  data: T | null;
  error: string | null;
}

/**
 * Loads read-only server data that is not kept for offline use. `key` identifies what is
 * loaded (null: nothing to load). Without a connection the state is "offline" instead of an
 * error, and the data is requested again when the connection returns. While the same key is
 * reloaded the previous data stays available.
 */
export function useRemoteData<T>(
  key: string | null,
  load: () => Promise<T>,
  online: boolean,
  errorFallback: string,
): RemoteData<T> {
  const [state, setState] = useState<State<T>>({ key: null, status: "idle", data: null, error: null });
  const [attempt, setAttempt] = useState(0);
  const reload = useCallback(() => setAttempt((value) => value + 1), []);

  useEffect(() => {
    if (key === null) {
      setState({ key, status: "idle", data: null, error: null });
      return;
    }
    if (!online) {
      setState({ key, status: "offline", data: null, error: null });
      return;
    }

    let cancelled = false;
    setState((previous) => ({
      key,
      status: "loading",
      data: previous.key === key ? previous.data : null,
      error: null,
    }));
    load()
      .then((data) => {
        if (!cancelled) {
          setState({ key, status: "ready", data, error: null });
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setState(
            isNetworkError(error)
              ? { key, status: "offline", data: null, error: null }
              : { key, status: "error", data: null, error: getErrorMessage(error, errorFallback) },
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [key, load, online, errorFallback, attempt]);

  // A key that changed in this render has not been picked up by the effect yet.
  if (state.key !== key) {
    return { status: key === null ? "idle" : "loading", data: null, error: null, reload };
  }
  return { status: state.status, data: state.data, error: state.error, reload };
}
