import { configure, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ForecastPanel } from "@/components/ForecastPanel";
import { ForecastPoint } from "@/types";
import { formatForecastTime } from "@/utils/forecastChart";
import { httpError, networkError } from "../offline/helpers";

const { getHouseholds, getHouseholdForecast, syncState } = vi.hoisted(() => ({
  getHouseholds: vi.fn(),
  getHouseholdForecast: vi.fn(),
  syncState: { online: true },
}));

vi.mock("@/services/api", () => ({
  forecastService: { getHouseholds, getHouseholdForecast },
}));

vi.mock("@/hooks/useSyncStatus", () => ({
  useSyncStatus: () => ({ online: syncState.online, pending: 0, syncing: false, lastSyncedAt: null, lastError: null }),
}));

// The filter is debounced, so these tests wait on real timers; leave room for a busy CI runner.
const WAIT = { timeout: 5000 };
configure({ asyncUtilTimeout: WAIT.timeout });

const START = Date.parse("2026-06-08T10:00:00Z");

function forecast(length: number, overrides: Partial<ForecastPoint> = {}): ForecastPoint[] {
  return Array.from({ length }, (_, index) => ({
    targetTimestamp: new Date(START + index * 1_800_000).toISOString(),
    predictedKwh: 0.5 + index * 0.25,
    lowerBoundKwh: 0.25 + index * 0.25,
    upperBoundKwh: 1 + index * 0.25,
    confidence: 0.95,
    riskLevel: "LOW" as const,
    modelType: "ngboost",
    modelVersion: "2026.06",
    ...overrides,
  }));
}

describe("ForecastPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    syncState.online = true;
    getHouseholds.mockResolvedValue(["MAC000002", "MAC000008"]);
    getHouseholdForecast.mockResolvedValue(forecast(4));
  });

  it("shows the forecast of the first household with its latest value", async () => {
    const points = forecast(4);
    getHouseholdForecast.mockResolvedValue(points);
    render(<ForecastPanel />);

    expect(screen.getByRole("heading", { name: "Consumption forecast" })).toBeInTheDocument();
    expect(await screen.findAllByTestId("forecast-point")).toHaveLength(4);
    expect(screen.getAllByTestId("forecast-band")).toHaveLength(1);
    expect(screen.getByLabelText("Household")).toHaveValue("MAC000002");
    expect(getHouseholds).toHaveBeenCalledWith("");
    expect(getHouseholdForecast).toHaveBeenCalledWith("MAC000002", 96);

    const latest = screen.getByText(`Latest forecast, for ${formatForecastTime(points[3].targetTimestamp)}`);
    expect(latest.nextSibling).toHaveTextContent("1.25 kWh");
    expect(
      screen.getByText("Expected between 1.00 and 1.75 kWh. Low risk. Model: ngboost 2026.06."),
    ).toBeInTheDocument();
  });

  it("draws no band when the model gives no interval", async () => {
    getHouseholdForecast.mockResolvedValue(forecast(3, { lowerBoundKwh: null, upperBoundKwh: null, confidence: null }));
    render(<ForecastPanel />);

    expect(await screen.findAllByTestId("forecast-point")).toHaveLength(3);
    expect(screen.queryByTestId("forecast-band")).not.toBeInTheDocument();
    expect(screen.getByText("Low risk. Model: ngboost 2026.06.")).toBeInTheDocument();
  });

  it("loads the forecast of the household the user picks", async () => {
    const user = userEvent.setup();
    render(<ForecastPanel />);
    await screen.findAllByTestId("forecast-point");
    getHouseholdForecast.mockResolvedValue(forecast(7));

    await user.selectOptions(screen.getByLabelText("Household"), "MAC000008");

    expect(await screen.findAllByTestId("forecast-point")).toHaveLength(7);
    expect(getHouseholdForecast).toHaveBeenLastCalledWith("MAC000008", 96);
    expect(screen.getByRole("table", { name: "Forecast values of household MAC000008" })).toBeInTheDocument();
  });

  it("ignores a forecast that arrives after another household was picked", async () => {
    const user = userEvent.setup();
    const pending = new Map<string, (points: ForecastPoint[]) => void>();
    getHouseholdForecast.mockImplementation(
      (householdId: string) => new Promise<ForecastPoint[]>((resolve) => pending.set(householdId, resolve)),
    );
    render(<ForecastPanel />);
    await vi.waitFor(() => expect(pending.has("MAC000002")).toBe(true), WAIT);

    await user.selectOptions(screen.getByLabelText("Household"), "MAC000008");
    await vi.waitFor(() => expect(pending.has("MAC000008")).toBe(true), WAIT);
    pending.get("MAC000008")!(forecast(7));
    expect(await screen.findAllByTestId("forecast-point")).toHaveLength(7);

    pending.get("MAC000002")!(forecast(3));
    await new Promise((resolve) => setTimeout(resolve, 50));

    expect(screen.getAllByTestId("forecast-point")).toHaveLength(7);
    expect(screen.getByRole("table", { name: "Forecast values of household MAC000008" })).toBeInTheDocument();
  });

  it("ignores a household list that arrives after a newer filter was applied", async () => {
    const user = userEvent.setup();
    render(<ForecastPanel />);
    await screen.findAllByTestId("forecast-point");
    const pending = new Map<string, (ids: string[]) => void>();
    getHouseholds.mockImplementation((query: string) => new Promise<string[]>((resolve) => pending.set(query, resolve)));

    const filter = screen.getByLabelText("Filter households");
    await user.type(filter, "A");
    await vi.waitFor(() => expect(pending.has("A")).toBe(true), WAIT);
    await user.type(filter, "B");
    await vi.waitFor(() => expect(pending.has("AB")).toBe(true), WAIT);

    pending.get("AB")!(["AB000001"]);
    await vi.waitFor(() => expect(screen.getByLabelText("Household")).toHaveValue("AB000001"), WAIT);
    pending.get("A")!(["A0000001", "A0000002"]);
    await new Promise((resolve) => setTimeout(resolve, 50));

    expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual(["AB000001"]);
  });

  it("filters the household list on the server", async () => {
    const user = userEvent.setup();
    render(<ForecastPanel />);
    await screen.findAllByTestId("forecast-point");
    getHouseholds.mockResolvedValue(["MAC000008"]);

    await user.type(screen.getByLabelText("Filter households"), " mac0000 ");

    await vi.waitFor(() => expect(getHouseholds).toHaveBeenLastCalledWith("mac0000"), WAIT);
    // One request for the initial list and one for the whole typed text: keystrokes are debounced.
    expect(getHouseholds.mock.calls).toEqual([[""], ["mac0000"]]);
    await vi.waitFor(() => expect(screen.getByLabelText("Household")).toHaveValue("MAC000008"), WAIT);
    await vi.waitFor(() => expect(getHouseholdForecast).toHaveBeenLastCalledWith("MAC000008", 96), WAIT);
    expect(screen.getAllByRole("option")).toHaveLength(1);
  });

  it("says when no household matches the filter", async () => {
    const user = userEvent.setup();
    render(<ForecastPanel />);
    await screen.findAllByTestId("forecast-point");
    getHouseholds.mockResolvedValue([]);

    await user.type(screen.getByLabelText("Filter households"), "XYZ");

    expect(await screen.findByText('No household starts with "XYZ".')).toBeInTheDocument();
    expect(screen.queryByTestId("forecast-point")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Household")).toBeDisabled();
  });

  it("hints at the filter when the list is cut off", async () => {
    getHouseholds.mockResolvedValue(Array.from({ length: 200 }, (_, index) => `MAC${String(index).padStart(6, "0")}`));
    render(<ForecastPanel />);

    expect(await screen.findByText(/Showing the first 200 households/)).toBeInTheDocument();
  });

  it("shows loading states while the data is on its way", async () => {
    let resolveHouseholds: (ids: string[]) => void = () => undefined;
    let resolveForecast: (points: ForecastPoint[]) => void = () => undefined;
    getHouseholds.mockReturnValue(new Promise<string[]>((resolve) => (resolveHouseholds = resolve)));
    getHouseholdForecast.mockReturnValue(new Promise<ForecastPoint[]>((resolve) => (resolveForecast = resolve)));
    render(<ForecastPanel />);

    expect(screen.getByRole("status")).toHaveTextContent("Loading households...");
    expect(screen.getByRole("button", { name: "Refresh forecast" })).toBeDisabled();

    resolveHouseholds(["MAC000002"]);
    expect(await screen.findByText("Loading forecast...")).toBeInTheDocument();

    resolveForecast(forecast(2));
    expect(await screen.findAllByTestId("forecast-point")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Refresh forecast" })).toBeEnabled();
  });

  it("shows an empty state when no household has forecasts", async () => {
    getHouseholds.mockResolvedValue([]);
    render(<ForecastPanel />);

    expect(await screen.findByText(/No forecasts yet\. Households appear here/)).toBeInTheDocument();
    expect(getHouseholdForecast).not.toHaveBeenCalled();
  });

  it("shows an empty state when the household has no forecasts", async () => {
    getHouseholdForecast.mockResolvedValue([]);
    render(<ForecastPanel />);

    expect(await screen.findByText("No forecasts yet for household MAC000002.")).toBeInTheDocument();
    expect(screen.queryByTestId("forecast-point")).not.toBeInTheDocument();
  });

  it("shows the server error and retries on request", async () => {
    const user = userEvent.setup();
    getHouseholdForecast.mockRejectedValueOnce(httpError(500, "Database is down"));
    render(<ForecastPanel />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Failed to load the forecast");
    expect(alert).toHaveTextContent("Database is down");

    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findAllByTestId("forecast-point")).toHaveLength(4);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows an error when the household list cannot be loaded", async () => {
    getHouseholds.mockRejectedValue(httpError(403, "Forbidden"));
    render(<ForecastPanel />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Failed to load households");
    expect(getHouseholdForecast).not.toHaveBeenCalled();
  });

  it("shows an offline state without calling the server and loads when the connection returns", async () => {
    syncState.online = false;
    const { rerender } = render(<ForecastPanel />);

    expect(screen.getByRole("status")).toHaveTextContent("You are offline.");
    expect(screen.getByRole("button", { name: "Refresh forecast" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(getHouseholds).not.toHaveBeenCalled();

    syncState.online = true;
    rerender(<ForecastPanel />);

    expect(await screen.findAllByTestId("forecast-point")).toHaveLength(4);
    expect(screen.queryByText("You are offline.")).not.toBeInTheDocument();
  });

  it("treats an unreachable server as offline instead of failing", async () => {
    const user = userEvent.setup();
    getHouseholds.mockRejectedValueOnce(networkError());
    render(<ForecastPanel />);

    expect(await screen.findByText("Server unreachable.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findAllByTestId("forecast-point")).toHaveLength(4);
  });
});
