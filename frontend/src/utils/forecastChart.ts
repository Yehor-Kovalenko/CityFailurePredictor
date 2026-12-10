import { ForecastPoint, RiskLevel } from "../types";

export const RISK_LEVELS: readonly RiskLevel[] = ["LOW", "MEDIUM", "HIGH", "CRITICAL"];

export const RISK_LABELS: Record<RiskLevel, string> = {
  LOW: "Low",
  MEDIUM: "Medium",
  HIGH: "High",
  CRITICAL: "Critical",
};

// Each level has its own colour and its own marker shape, so the level never depends on colour alone.
export const RISK_COLORS: Record<RiskLevel, string> = {
  LOW: "#0aac23",
  MEDIUM: "#fbb315",
  HIGH: "#f18a59",
  CRITICAL: "#dc3c3d",
};

export interface ChartSize {
  width: number;
  height: number;
}

export interface ChartMark {
  x: number;
  y: number;
  radius: number;
  point: ForecastPoint;
}

export interface ChartTick {
  position: number;
  label: string;
}

export interface TimeTick extends ChartTick {
  anchor: "start" | "middle" | "end";
}

export interface ForecastChartModel {
  plot: { left: number; right: number; top: number; bottom: number };
  marks: ChartMark[];
  line: string;
  bands: string[];
  yTicks: ChartTick[];
  xTicks: TimeTick[];
}

const MARGIN = { top: 26, right: 12, bottom: 28, left: 44 };
const MIN_TICK_SPACING = 96;
const MIN_RADIUS = 1.5;
const MAX_RADIUS = 4;
const MIN_ELEVATED_RADIUS = 3.5;

/** Maps a value from the domain to the range; a domain without extent maps to the middle of the range. */
export function linearScale(
  [domainStart, domainEnd]: readonly [number, number],
  [rangeStart, rangeEnd]: readonly [number, number],
): (value: number) => number {
  const extent = domainEnd - domainStart;
  if (extent === 0) {
    return () => (rangeStart + rangeEnd) / 2;
  }
  return (value) => rangeStart + ((value - domainStart) / extent) * (rangeEnd - rangeStart);
}

/** Axis values from 0 up to a round number that is not below `max`, in at most `maxSteps` equal steps. */
export function niceTicks(max: number, maxSteps = 4): number[] {
  if (!Number.isFinite(max) || max <= 0) {
    return [0, 1];
  }
  const rawStep = max / maxSteps;
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  const step = [1, 2, 5, 10].map((factor) => factor * magnitude).find((candidate) => candidate >= rawStep * (1 - 1e-9))!;
  const count = Math.max(1, Math.ceil((max / step) * (1 - 1e-9)));
  // toPrecision removes binary noise such as 0.30000000000000004 without flattening very small steps.
  return Array.from({ length: count + 1 }, (_, index) => Number((index * step).toPrecision(12)));
}

/** Evenly spread indices of `count` items, always including the first and the last one. */
export function tickIndices(count: number, maxTicks: number): number[] {
  if (count <= 0) {
    return [];
  }
  const ticks = Math.min(count, Math.max(2, Math.floor(maxTicks)));
  if (ticks === 1) {
    return [0];
  }
  const indices = Array.from({ length: ticks }, (_, tick) => Math.round((tick * (count - 1)) / (ticks - 1)));
  return [...new Set(indices)];
}

/** The `points` attribute of an SVG polyline or polygon. */
export function toSvgPoints(coordinates: ReadonlyArray<readonly [number, number]>): string {
  return coordinates.map(([x, y]) => `${roundTo(x, 2)},${roundTo(y, 2)}`).join(" ");
}

/**
 * One polygon per run of neighbouring values that have both bounds: the upper bounds
 * from left to right, then the lower bounds back. A run of one value is a vertical line.
 */
export function bandPolygons(
  bounds: ReadonlyArray<{ x: number; yLower: number; yUpper: number } | null>,
): string[] {
  const polygons: string[] = [];
  let run: Array<{ x: number; yLower: number; yUpper: number }> = [];
  const closeRun = () => {
    if (run.length > 0) {
      const upper = run.map((item) => [item.x, item.yUpper] as const);
      const lower = run.map((item) => [item.x, item.yLower] as const).reverse();
      polygons.push(toSvgPoints([...upper, ...lower]));
      run = [];
    }
  };
  for (const item of bounds) {
    if (item) {
      run.push(item);
    } else {
      closeRun();
    }
  }
  closeRun();
  return polygons;
}

/** Index of the position closest to `target`; -1 for an empty list. */
export function nearestIndex(positions: readonly number[], target: number): number {
  let best = -1;
  let bestDistance = Number.POSITIVE_INFINITY;
  positions.forEach((position, index) => {
    const distance = Math.abs(position - target);
    if (distance < bestDistance) {
      best = index;
      bestDistance = distance;
    }
  });
  return best;
}

/** Path of a risk marker centred on (x, y): circle, diamond, triangle or square by rising level. */
export function markerPath(level: RiskLevel, x: number, y: number, radius: number): string {
  const at = (dx: number, dy: number) => `${roundTo(x + dx * radius, 2)},${roundTo(y + dy * radius, 2)}`;
  switch (level) {
    case "MEDIUM":
      return `M${at(0, -1)} L${at(1, 0)} L${at(0, 1)} L${at(-1, 0)} Z`;
    case "HIGH":
      return `M${at(0, -1)} L${at(1, 1)} L${at(-1, 1)} Z`;
    case "CRITICAL":
      return `M${at(-1, -1)} L${at(1, -1)} L${at(1, 1)} L${at(-1, 1)} Z`;
    default: {
      const r = roundTo(radius, 2);
      return `M${at(-1, 0)} A${r},${r} 0 1,0 ${at(1, 0)} A${r},${r} 0 1,0 ${at(-1, 0)} Z`;
    }
  }
}

export function formatKwh(value: number): string {
  if (value >= 100) {
    return value.toFixed(0);
  }
  return value.toFixed(value >= 10 ? 1 : 2);
}

/** Viewport x of a pointer translated to the chart's own coordinates; 0 when the chart has no layout. */
export function pointerToChartX(clientX: number, bounds: { left: number; width: number } | undefined, chartWidth: number): number {
  if (!bounds || bounds.width <= 0) {
    return 0;
  }
  return ((clientX - bounds.left) / bounds.width) * chartWidth;
}

/** One value in words, e.g. for the accessible value of the chart. */
export function describePoint(point: ForecastPoint): string {
  const interval =
    point.lowerBoundKwh !== null && point.upperBoundKwh !== null
      ? `, interval ${formatKwh(point.lowerBoundKwh)} to ${formatKwh(point.upperBoundKwh)} kWh`
      : "";
  return (
    `${formatForecastTime(point.targetTimestamp)}, ${formatKwh(point.predictedKwh)} kWh${interval}, ` +
    `${RISK_LABELS[point.riskLevel].toLowerCase()} risk`
  );
}

// Intl instead of date-fns `format`, which would add about 15 kB to the bundle.
const DAY_FORMAT = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const TIME_FORMAT = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

/** Local time, e.g. "8 Jun 14:30" or "14:30". */
export function formatForecastTime(timestamp: string, withDate = true): string {
  const date = new Date(timestamp);
  return withDate ? `${DAY_FORMAT.format(date)} ${TIME_FORMAT.format(date)}` : TIME_FORMAT.format(date);
}

function spansSeveralDays(points: readonly ForecastPoint[]): boolean {
  if (points.length === 0) {
    return false;
  }
  const day = (timestamp: string) => new Date(timestamp).toDateString();
  return day(points[0].targetTimestamp) !== day(points[points.length - 1].targetTimestamp);
}

function hasBounds(point: ForecastPoint): point is ForecastPoint & { lowerBoundKwh: number; upperBoundKwh: number } {
  return point.lowerBoundKwh !== null && point.upperBoundKwh !== null;
}

function tickDecimals(step: number): number {
  const decimals = -Math.floor(Math.log10(step));
  return Number.isFinite(decimals) ? Math.min(6, Math.max(0, decimals)) : 0;
}

function tickAnchor(tick: number, count: number): TimeTick["anchor"] {
  if (count > 1 && tick === 0) {
    return "start";
  }
  return count > 1 && tick === count - 1 ? "end" : "middle";
}

/** Geometry of the chart for points sorted by target timestamp. */
export function buildForecastChart(points: readonly ForecastPoint[], size: ChartSize): ForecastChartModel {
  const plot = {
    left: MARGIN.left,
    right: Math.max(MARGIN.left + 1, size.width - MARGIN.right),
    top: MARGIN.top,
    bottom: Math.max(MARGIN.top + 1, size.height - MARGIN.bottom),
  };
  const plotWidth = plot.right - plot.left;

  const times = points.map((point) => new Date(point.targetTimestamp).getTime());
  const highest = Math.max(0, ...points.map((point) => Math.max(point.predictedKwh, point.upperBoundKwh ?? 0)));
  const yValues = niceTicks(highest);
  const xScale = linearScale([times[0] ?? 0, times[times.length - 1] ?? 0], [plot.left, plot.right]);
  const yScale = linearScale([0, yValues[yValues.length - 1]], [plot.bottom, plot.top]);

  const spacing = points.length > 1 ? plotWidth / (points.length - 1) : plotWidth;
  const baseRadius = Math.min(MAX_RADIUS, Math.max(MIN_RADIUS, spacing * 0.4));
  const marks = points.map((point, index) => ({
    x: xScale(times[index]),
    y: yScale(point.predictedKwh),
    radius: point.riskLevel === "LOW" ? baseRadius : Math.max(baseRadius, MIN_ELEVATED_RADIUS),
    point,
  }));

  const decimals = tickDecimals(yValues[1]);
  const withDate = spansSeveralDays(points);
  const ticks = tickIndices(points.length, plotWidth / MIN_TICK_SPACING);

  return {
    plot,
    marks,
    line: toSvgPoints(marks.map((mark) => [mark.x, mark.y] as const)),
    bands: bandPolygons(
      points.map((point, index) =>
        hasBounds(point)
          ? { x: marks[index].x, yLower: yScale(point.lowerBoundKwh), yUpper: yScale(point.upperBoundKwh) }
          : null,
      ),
    ),
    yTicks: yValues.map((value) => ({ position: yScale(value), label: value.toFixed(decimals) })),
    xTicks: ticks.map((index, tick) => ({
      position: marks[index].x,
      label: formatForecastTime(points[index].targetTimestamp, withDate),
      anchor: tickAnchor(tick, ticks.length),
    })),
  };
}

/** What the chart shows, in one sentence, for readers who cannot see it. */
export function describeForecast(householdId: string, points: readonly ForecastPoint[]): string {
  if (points.length === 0) {
    return `No consumption forecast for household ${householdId}.`;
  }
  const latest = points[points.length - 1];
  const values = points.map((point) => point.predictedKwh);
  const elevated = points.filter((point) => point.riskLevel === "HIGH" || point.riskLevel === "CRITICAL").length;
  return (
    `Predicted consumption of household ${householdId}: ${points.length} value${points.length === 1 ? "" : "s"} ` +
    `from ${formatForecastTime(points[0].targetTimestamp)} to ${formatForecastTime(latest.targetTimestamp)}, ` +
    `between ${formatKwh(Math.min(...values))} and ${formatKwh(Math.max(...values))} kWh. ` +
    `Latest: ${formatKwh(latest.predictedKwh)} kWh, ${RISK_LABELS[latest.riskLevel].toLowerCase()} risk. ` +
    `${elevated} value${elevated === 1 ? "" : "s"} at high or critical risk.`
  );
}

function roundTo(value: number, decimals: number): number {
  const factor = 10 ** decimals;
  return Math.round(value * factor) / factor;
}
