import { ReactNode, useCallback, useEffect, useId, useState } from "react";
import { AlertCircle, CloudOff, RefreshCw } from "lucide-react";
import { forecastService } from "../services/api";
import { useSyncStatus } from "../hooks/useSyncStatus";
import { useRemoteData } from "../hooks/useRemoteData";
import { ForecastPoint } from "../types";
import { formatForecastTime, formatKwh, RISK_LABELS } from "../utils/forecastChart";
import { ForecastChart } from "./ForecastChart";

/** Two days of half-hourly values. */
const FORECAST_POINTS = 96;
/** The server never lists more households than this; a full list may be incomplete. */
const HOUSEHOLD_LIST_CAP = 200;
const FILTER_DEBOUNCE_MS = 300;

function Notice({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <p role="status" className="rounded-lg border border-dark-600 bg-dark-900/60 px-4 py-6 text-center text-sm text-dark-300">
      {children}
    </p>
  );
}

function OfflineNotice({ online, onRetry }: Readonly<{ online: boolean; onRetry: () => void }>) {
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-200"
    >
      <CloudOff size={18} className="shrink-0" aria-hidden="true" />
      <p className="min-w-0 flex-1">
        <span className="font-semibold">{online ? "Server unreachable." : "You are offline."}</span>{" "}
        The consumption forecast is not stored on this device. It loads again when the connection returns.
      </p>
      {online && (
        <button onClick={onRetry} className="rounded-lg border border-amber-500/40 px-3 py-1.5 font-medium hover:bg-amber-500/20">
          Try again
        </button>
      )}
    </div>
  );
}

function ErrorNotice({ title, message, onRetry }: Readonly<{ title: string; message: string | null; onRetry: () => void }>) {
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center gap-3 rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-3 text-sm text-red-200"
    >
      <AlertCircle size={18} className="shrink-0" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <p className="font-semibold">{title}</p>
        {message && message !== title && <p className="break-words">{message}</p>}
      </div>
      <button onClick={onRetry} className="rounded-lg border border-red-500/40 px-3 py-1.5 font-medium hover:bg-red-500/20">
        Try again
      </button>
    </div>
  );
}

function LatestValue({ point }: Readonly<{ point: ForecastPoint }>) {
  const model = [point.modelType, point.modelVersion].filter(Boolean).join(" ");
  return (
    <div>
      <p className="text-sm text-dark-300">Latest forecast, for {formatForecastTime(point.targetTimestamp)}</p>
      <p className="text-3xl font-bold text-white">
        {formatKwh(point.predictedKwh)} <span className="text-base font-medium text-dark-300">kWh</span>
      </p>
      <p className="text-sm text-dark-300">
        {point.lowerBoundKwh !== null && point.upperBoundKwh !== null &&
          `Expected between ${formatKwh(point.lowerBoundKwh)} and ${formatKwh(point.upperBoundKwh)} kWh. `}
        {RISK_LABELS[point.riskLevel]} risk.{model && ` Model: ${model}.`}
      </p>
    </div>
  );
}

export function ForecastPanel() {
  const { online } = useSyncStatus();
  const headingId = useId();
  const filterId = useId();
  const householdId = useId();
  const [filter, setFilter] = useState("");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState("");
  // The last loaded list stays in place while a new filter is being applied.
  const [householdIds, setHouseholdIds] = useState<string[] | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(filter.trim()), FILTER_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [filter]);

  const loadHouseholds = useCallback(() => forecastService.getHouseholds(query), [query]);
  const households = useRemoteData(`households:${query}`, loadHouseholds, online, "Failed to load households");
  const loadedHouseholds = households.status === "ready" ? households.data : null;

  useEffect(() => {
    if (loadedHouseholds) {
      setHouseholdIds(loadedHouseholds);
      setSelected((current) => (loadedHouseholds.includes(current) ? current : loadedHouseholds[0] ?? ""));
    }
  }, [loadedHouseholds]);

  const loadForecast = useCallback(
    () => forecastService.getHouseholdForecast(selected, FORECAST_POINTS),
    [selected],
  );
  const forecast = useRemoteData(selected || null, loadForecast, online, "Failed to load the forecast");

  const refresh = () => {
    households.reload();
    forecast.reload();
  };
  const loading = households.status === "loading" || forecast.status === "loading";

  let body: ReactNode;
  if (households.status === "offline" || forecast.status === "offline") {
    body = <OfflineNotice online={online} onRetry={refresh} />;
  } else if (households.status === "error") {
    body = <ErrorNotice title="Failed to load households" message={households.error} onRetry={households.reload} />;
  } else if (!householdIds) {
    body = <Notice>Loading households...</Notice>;
  } else if (householdIds.length === 0) {
    body = (
      <Notice>
        {query
          ? `No household starts with "${query}".`
          : "No forecasts yet. Households appear here once predictions have been evaluated."}
      </Notice>
    );
  } else if (forecast.status === "error") {
    body = <ErrorNotice title="Failed to load the forecast" message={forecast.error} onRetry={forecast.reload} />;
  } else if (!forecast.data) {
    body = <Notice>Loading forecast...</Notice>;
  } else if (forecast.data.length === 0) {
    body = <Notice>No forecasts yet for household {selected}.</Notice>;
  } else {
    body = (
      <div className="flex flex-col gap-4">
        <LatestValue point={forecast.data[forecast.data.length - 1]} />
        <ForecastChart householdId={selected} points={forecast.data} />
      </div>
    );
  }

  return (
    <section
      aria-labelledby={headingId}
      className="bg-gradient-to-br from-dark-700 to-dark-800 border border-dark-600 rounded-xl p-4 sm:p-6"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 id={headingId} className="text-xl sm:text-2xl font-bold text-white">
            Consumption forecast
          </h2>
          <p className="mt-1 text-sm text-dark-300">
            Predicted electricity consumption of a household per half hour, with the model's uncertainty interval.
          </p>
        </div>
        <button
          onClick={refresh}
          disabled={loading || !online}
          className="shrink-0 p-2 rounded-lg bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
          title="Refresh forecast"
          aria-label="Refresh forecast"
        >
          <RefreshCw size={20} className={loading ? "animate-spin" : ""} aria-hidden="true" />
        </button>
      </div>

      <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div className="min-w-0">
          <label htmlFor={filterId} className="block text-sm font-medium text-dark-200">
            Filter households
          </label>
          <input
            id={filterId}
            type="search"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            placeholder="Start of the household id"
            autoComplete="off"
            className="mt-1 w-full rounded-lg border border-dark-600 bg-dark-900 px-3 py-2 text-white placeholder-dark-400 focus:border-blue-500 focus:ring-blue-500"
          />
        </div>
        <div className="min-w-0">
          <label htmlFor={householdId} className="block text-sm font-medium text-dark-200">
            Household
          </label>
          <select
            id={householdId}
            value={selected}
            onChange={(event) => setSelected(event.target.value)}
            disabled={!householdIds || householdIds.length === 0}
            className="mt-1 w-full rounded-lg border border-dark-600 bg-dark-900 px-3 py-2 text-white focus:border-blue-500 focus:ring-blue-500 disabled:opacity-50"
          >
            {(householdIds ?? []).map((id) => (
              <option key={id} value={id}>
                {id}
              </option>
            ))}
          </select>
        </div>
      </div>
      {householdIds && householdIds.length >= HOUSEHOLD_LIST_CAP && (
        <p className="mt-2 text-xs text-dark-300">
          Showing the first {HOUSEHOLD_LIST_CAP} households. Use the filter to find the others.
        </p>
      )}

      <div className="mt-4">{body}</div>
    </section>
  );
}
