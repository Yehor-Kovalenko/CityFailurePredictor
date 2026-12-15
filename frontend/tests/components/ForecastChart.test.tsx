import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { ForecastChart } from "@/components/ForecastChart";
import { ForecastPoint } from "@/types";
import { describeForecast, describePoint, formatForecastTime } from "@/utils/forecastChart";

const START = Date.parse("2026-06-08T10:00:00Z");

function point(index: number, overrides: Partial<ForecastPoint> = {}): ForecastPoint {
  return {
    targetTimestamp: new Date(START + index * 1_800_000).toISOString(),
    predictedKwh: 0.5 + index * 0.25,
    lowerBoundKwh: 0.25 + index * 0.25,
    upperBoundKwh: 1 + index * 0.25,
    confidence: 0.95,
    riskLevel: "LOW",
    modelType: "ngboost",
    modelVersion: "1",
    ...overrides,
  };
}

const withoutBounds = { lowerBoundKwh: null, upperBoundKwh: null, confidence: null };

describe("ForecastChart", () => {
  it("draws one marker per value, the prediction line and the interval band", () => {
    const points = [point(0), point(1, { riskLevel: "MEDIUM" }), point(2, { riskLevel: "CRITICAL" }), point(3)];
    render(<ForecastChart householdId="MAC000008" points={points} />);

    const markers = screen.getAllByTestId("forecast-point");
    expect(markers).toHaveLength(4);
    expect(markers.map((marker) => marker.getAttribute("data-risk")).sort()).toEqual(["CRITICAL", "LOW", "LOW", "MEDIUM"]);
    expect(new Set(markers.map((marker) => marker.getAttribute("fill"))).size).toBe(3);
    expect(screen.getByTestId("forecast-line").getAttribute("points")?.split(" ")).toHaveLength(4);

    const bands = screen.getAllByTestId("forecast-band");
    expect(bands).toHaveLength(1);
    expect(bands[0].getAttribute("points")?.split(" ")).toHaveLength(8);
    expect(screen.getByText("95% interval")).toBeInTheDocument();
  });

  it("draws no band when the bounds are missing", () => {
    const points = [point(0, withoutBounds), point(1, withoutBounds), point(2, withoutBounds)];
    render(<ForecastChart householdId="MAC000008" points={points} />);

    expect(screen.getAllByTestId("forecast-point")).toHaveLength(3);
    expect(screen.queryByTestId("forecast-band")).not.toBeInTheDocument();
    expect(screen.queryByText(/interval/)).not.toBeInTheDocument();
  });

  it("interrupts the band where single values have no bounds", () => {
    const points = [point(0), point(1), point(2, withoutBounds), point(3), point(4)];
    render(<ForecastChart householdId="MAC000008" points={points} />);

    expect(screen.getAllByTestId("forecast-band")).toHaveLength(2);
  });

  it("describes the chart in text and offers the numbers as a table", () => {
    const points = [point(0), point(1, { riskLevel: "HIGH" }), point(2, withoutBounds)];
    render(<ForecastChart householdId="MAC000008" points={points} />);

    expect(screen.getByRole("img", { name: describeForecast("MAC000008", points) })).toBeInTheDocument();

    const table = screen.getByRole("table", { name: "Forecast values of household MAC000008" });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(4);
    expect(within(rows[2]).getByRole("rowheader")).toHaveTextContent(formatForecastTime(points[1].targetTimestamp));
    expect(within(rows[2]).getAllByRole("cell").map((cell) => cell.textContent)).toEqual(["0.75", "0.50", "1.25", "High"]);
    expect(within(rows[3]).getAllByRole("cell").map((cell) => cell.textContent)).toEqual([
      "1.00",
      "not available",
      "not available",
      "Low",
    ]);
  });

  it("reads single values with the keyboard and exposes them as the slider value", async () => {
    const user = userEvent.setup();
    const points = [point(0), point(1, { riskLevel: "HIGH" }), point(2, withoutBounds)];
    render(<ForecastChart householdId="MAC000008" points={points} />);
    const chart = screen.getByRole("slider", { name: /Forecast chart/ });
    const readout = screen.getByTestId("forecast-readout");

    expect(readout).toHaveTextContent("use the arrow keys");
    expect(chart).toHaveAttribute("aria-valuemax", "3");
    expect(chart).toHaveAttribute("aria-valuetext", describePoint(points[2]));

    await user.tab();
    expect(chart).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    expect(readout).toHaveTextContent("1.00 kWh");
    expect(readout).toHaveTextContent("Low risk");
    expect(readout).not.toHaveTextContent("interval");
    expect(chart).toHaveAttribute("aria-valuenow", "3");

    await user.keyboard("{ArrowLeft}");
    expect(readout).toHaveTextContent(formatForecastTime(points[1].targetTimestamp));
    expect(readout).toHaveTextContent("0.75 kWh");
    expect(readout).toHaveTextContent("interval 0.50–1.25 kWh");
    expect(readout).toHaveTextContent("High risk");
    expect(chart).toHaveAttribute("aria-valuenow", "2");
    expect(chart).toHaveAttribute("aria-valuetext", describePoint(points[1]));

    await user.keyboard("{Home}{ArrowLeft}");
    expect(readout).toHaveTextContent("0.50 kWh");
    await user.keyboard("{End}{ArrowRight}");
    expect(readout).toHaveTextContent("1.00 kWh");

    await user.keyboard("{Escape}");
    expect(readout).toHaveTextContent("use the arrow keys");
  });

  it("reads the value under the pointer and forgets it when the series changes", () => {
    const points = [point(0), point(1)];
    const { rerender } = render(<ForecastChart householdId="MAC000008" points={points} />);
    const readout = screen.getByTestId("forecast-readout");

    // jsdom has no layout, so every pointer position maps to the left edge.
    fireEvent.pointerMove(screen.getByTestId("forecast-hit-area"), { clientX: 0 });
    expect(readout).toHaveTextContent("0.50 kWh");

    rerender(<ForecastChart householdId="MAC000008" points={[point(1), point(2)]} />);
    expect(readout).toHaveTextContent("use the arrow keys");
  });
});
