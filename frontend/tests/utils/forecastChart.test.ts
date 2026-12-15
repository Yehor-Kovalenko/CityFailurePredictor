import { describe, expect, it } from "vitest";
import { ForecastPoint, RiskLevel } from "@/types";
import {
  bandPolygons,
  buildForecastChart,
  describeForecast,
  describePoint,
  formatForecastTime,
  formatKwh,
  linearScale,
  markerPath,
  nearestIndex,
  niceTicks,
  pointerToChartX,
  tickIndices,
  toSvgPoints,
} from "@/utils/forecastChart";

const START = Date.parse("2026-06-08T10:00:00Z");

function point(index: number, overrides: Partial<ForecastPoint> = {}): ForecastPoint {
  return {
    targetTimestamp: new Date(START + index * 1_800_000).toISOString(),
    predictedKwh: 1,
    lowerBoundKwh: 0.5,
    upperBoundKwh: 1.5,
    confidence: 0.95,
    riskLevel: "LOW",
    modelType: "ngboost",
    modelVersion: "1",
    ...overrides,
  };
}

describe("linearScale", () => {
  it("maps the domain onto the range, also when the range is reversed", () => {
    const scale = linearScale([0, 10], [100, 0]);

    expect(scale(0)).toBe(100);
    expect(scale(2.5)).toBe(75);
    expect(scale(10)).toBe(0);
  });

  it("maps a domain without extent to the middle of the range", () => {
    expect(linearScale([5, 5], [0, 200])(5)).toBe(100);
  });
});

describe("niceTicks", () => {
  it.each([
    [1.9, [0, 0.5, 1, 1.5, 2]],
    [2, [0, 0.5, 1, 1.5, 2]],
    [0.42, [0, 0.2, 0.4, 0.6]],
    [41.27, [0, 20, 40, 60]],
    [0.012, [0, 0.005, 0.01, 0.015]],
  ])("covers %f with round steps", (max, expected) => {
    expect(niceTicks(max)).toEqual(expected);
  });

  it("keeps distinct steps for very small values", () => {
    expect(niceTicks(5e-7)).toEqual([0, 2e-7, 4e-7, 6e-7]);
    expect(niceTicks(0.3)).toEqual([0, 0.1, 0.2, 0.3]);
  });

  it("falls back to 0..1 when there is nothing to show", () => {
    expect(niceTicks(0)).toEqual([0, 1]);
    expect(niceTicks(Number.NaN)).toEqual([0, 1]);
  });
});

describe("tickIndices", () => {
  it("spreads the ticks evenly and keeps both ends", () => {
    expect(tickIndices(96, 4)).toEqual([0, 32, 63, 95]);
    expect(tickIndices(96, 2.7)).toEqual([0, 95]);
  });

  it("never asks for more ticks than there are values", () => {
    expect(tickIndices(3, 10)).toEqual([0, 1, 2]);
    expect(tickIndices(1, 4)).toEqual([0]);
    expect(tickIndices(0, 4)).toEqual([]);
  });
});

describe("path building", () => {
  it("formats polyline points", () => {
    expect(toSvgPoints([[0, 10], [12.345, 6.789]])).toBe("0,10 12.35,6.79");
  });

  it("builds one closed polygon for a run of values with bounds", () => {
    expect(
      bandPolygons([
        { x: 0, yLower: 90, yUpper: 50 },
        { x: 10, yLower: 80, yUpper: 40 },
        { x: 20, yLower: 70, yUpper: 30 },
      ]),
    ).toEqual(["0,50 10,40 20,30 20,70 10,80 0,90"]);
  });

  it("splits the band where bounds are missing", () => {
    const polygons = bandPolygons([
      { x: 0, yLower: 90, yUpper: 50 },
      { x: 10, yLower: 80, yUpper: 40 },
      null,
      { x: 30, yLower: 70, yUpper: 30 },
    ]);

    expect(polygons).toEqual(["0,50 10,40 10,80 0,90", "30,30 30,70"]);
    expect(bandPolygons([null, null])).toEqual([]);
  });

  it("draws a different marker shape for every risk level", () => {
    const levels: RiskLevel[] = ["LOW", "MEDIUM", "HIGH", "CRITICAL"];
    const paths = levels.map((level) => markerPath(level, 10, 10, 4));

    expect(new Set(paths).size).toBe(4);
    expect(paths[1]).toBe("M10,6 L14,10 L10,14 L6,10 Z");
    expect(paths[3]).toBe("M6,6 L14,6 L14,14 L6,14 Z");
  });
});

describe("nearestIndex", () => {
  it("finds the closest position", () => {
    expect(nearestIndex([0, 10, 20], 14)).toBe(1);
    expect(nearestIndex([0, 10, 20], 16)).toBe(2);
    expect(nearestIndex([0, 10, 20], -50)).toBe(0);
    expect(nearestIndex([], 5)).toBe(-1);
  });
});

describe("pointerToChartX", () => {
  it("translates a viewport position into chart coordinates, also when the chart is scaled", () => {
    expect(pointerToChartX(150, { left: 50, width: 400 }, 400)).toBe(100);
    expect(pointerToChartX(150, { left: 50, width: 200 }, 400)).toBe(200);
  });

  it("falls back to the left edge without layout", () => {
    expect(pointerToChartX(150, { left: 0, width: 0 }, 400)).toBe(0);
    expect(pointerToChartX(150, undefined, 400)).toBe(0);
  });
});

describe("formatKwh", () => {
  it("keeps the precision readable", () => {
    expect(formatKwh(0.4239)).toBe("0.42");
    expect(formatKwh(41.27)).toBe("41.3");
    expect(formatKwh(120.4)).toBe("120");
  });
});

describe("formatForecastTime", () => {
  it("formats local time with and without the day", () => {
    const local = new Date(2026, 5, 8, 14, 30).toISOString();
    const midnight = new Date(2026, 11, 24, 0, 5).toISOString();

    expect(formatForecastTime(local)).toBe("8 Jun 14:30");
    expect(formatForecastTime(local, false)).toBe("14:30");
    expect(formatForecastTime(midnight)).toBe("24 Dec 00:05");
  });
});

describe("buildForecastChart", () => {
  const size = { width: 360, height: 240 };

  it("places the values inside the plot area, in time order and above the baseline", () => {
    const points = [point(0, { predictedKwh: 0 }), point(1, { predictedKwh: 1 }), point(3, { predictedKwh: 2, upperBoundKwh: 2 })];
    const chart = buildForecastChart(points, size);

    expect(chart.marks).toHaveLength(3);
    expect(chart.marks[0].x).toBe(chart.plot.left);
    expect(chart.marks[2].x).toBe(chart.plot.right);
    // The gap between the second and the third value is twice as long in time.
    expect(chart.marks[2].x - chart.marks[1].x).toBeCloseTo(2 * (chart.marks[1].x - chart.marks[0].x));
    expect(chart.marks[0].y).toBe(chart.plot.bottom);
    expect(chart.marks[2].y).toBe(chart.plot.top);
    expect(chart.line.split(" ")).toHaveLength(3);
    expect(chart.plot.right).toBeLessThanOrEqual(size.width);
  });

  it("scales the kWh axis to the upper bounds, starting at zero", () => {
    const chart = buildForecastChart([point(0, { upperBoundKwh: 3.7 }), point(1)], size);

    expect(chart.yTicks.map((tick) => tick.label)).toEqual(["0", "1", "2", "3", "4"]);
    expect(chart.yTicks[0].position).toBe(chart.plot.bottom);
    expect(chart.yTicks[4].position).toBe(chart.plot.top);
  });

  it("has a band only where bounds exist", () => {
    const withBounds = buildForecastChart([point(0), point(1), point(2)], size);
    const partly = buildForecastChart([point(0), point(1, { lowerBoundKwh: null }), point(2)], size);
    const without = buildForecastChart(
      [point(0, { lowerBoundKwh: null, upperBoundKwh: null }), point(1, { lowerBoundKwh: null, upperBoundKwh: null })],
      size,
    );

    expect(withBounds.bands).toHaveLength(1);
    expect(withBounds.bands[0].split(" ")).toHaveLength(6);
    expect(partly.bands).toHaveLength(2);
    expect(without.bands).toEqual([]);
  });

  it("labels the time axis with fewer ticks on a narrow chart", () => {
    const points = Array.from({ length: 96 }, (_, index) => point(index));
    const narrow = buildForecastChart(points, { width: 300, height: 220 });
    const wide = buildForecastChart(points, { width: 900, height: 260 });

    expect(narrow.xTicks).toHaveLength(2);
    expect(narrow.xTicks[0]).toMatchObject({ position: narrow.plot.left, anchor: "start" });
    expect(narrow.xTicks[1]).toMatchObject({
      position: narrow.plot.right,
      anchor: "end",
      label: formatForecastTime(points[95].targetTimestamp),
    });
    expect(wide.xTicks.length).toBeGreaterThan(narrow.xTicks.length);
  });

  it("shrinks the markers of a dense series but keeps elevated risk visible", () => {
    const points = Array.from({ length: 200 }, (_, index) => point(index, { riskLevel: index === 7 ? "CRITICAL" : "LOW" }));
    const chart = buildForecastChart(points, size);

    expect(chart.marks[0].radius).toBe(1.5);
    expect(chart.marks[7].radius).toBe(3.5);
  });

  it("survives values far below the precision of the axis labels", () => {
    const chart = buildForecastChart([point(0, { predictedKwh: 3e-7, lowerBoundKwh: 1e-7, upperBoundKwh: 5e-7 })], size);

    expect(chart.yTicks.length).toBeGreaterThan(1);
    expect(chart.yTicks[chart.yTicks.length - 1].position).toBe(chart.plot.top);
    expect(chart.marks[0].y).toBeGreaterThan(chart.plot.top);
    expect(chart.marks[0].y).toBeLessThan(chart.plot.bottom);
  });

  it("centres a single value and survives an empty series", () => {
    const single = buildForecastChart([point(0)], size);
    const empty = buildForecastChart([], size);

    expect(single.marks[0].x).toBe((single.plot.left + single.plot.right) / 2);
    expect(single.xTicks).toHaveLength(1);
    expect(empty.marks).toEqual([]);
    expect(empty.line).toBe("");
    expect(empty.xTicks).toEqual([]);
  });
});

describe("describePoint", () => {
  it("puts time, value, interval and risk into one phrase", () => {
    const high = point(1, { predictedKwh: 2.1, lowerBoundKwh: 1.7, upperBoundKwh: 2.6, riskLevel: "HIGH" });
    const bare = point(2, { predictedKwh: 0.4, lowerBoundKwh: null, upperBoundKwh: null });

    expect(describePoint(high)).toBe(
      `${formatForecastTime(high.targetTimestamp)}, 2.10 kWh, interval 1.70 to 2.60 kWh, high risk`,
    );
    expect(describePoint(bare)).toBe(`${formatForecastTime(bare.targetTimestamp)}, 0.40 kWh, low risk`);
  });
});

describe("describeForecast", () => {
  it("summarises the series in words", () => {
    const points = [point(0, { predictedKwh: 0.4 }), point(1, { predictedKwh: 2.1, riskLevel: "HIGH" })];
    const summary = describeForecast("MAC000008", points);

    expect(summary).toContain("household MAC000008: 2 values");
    expect(summary).toContain(`to ${formatForecastTime(points[1].targetTimestamp)}`);
    expect(summary).toContain("between 0.40 and 2.10 kWh");
    expect(summary).toContain("Latest: 2.10 kWh, high risk");
    expect(summary).toContain("1 value at high or critical risk");
  });

  it("says so when there is nothing", () => {
    expect(describeForecast("MAC000008", [])).toBe("No consumption forecast for household MAC000008.");
  });
});
