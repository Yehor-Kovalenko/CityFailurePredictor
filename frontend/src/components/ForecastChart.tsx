import { KeyboardEvent, PointerEvent, useEffect, useMemo, useState } from "react";
import { ForecastPoint, RiskLevel } from "../types";
import { useElementWidth } from "../hooks/useElementWidth";
import {
  buildForecastChart,
  describeForecast,
  describePoint,
  formatForecastTime,
  formatKwh,
  markerPath,
  nearestIndex,
  pointerToChartX,
  RISK_COLORS,
  RISK_LABELS,
  RISK_LEVELS,
} from "../utils/forecastChart";

interface ForecastChartProps {
  householdId: string;
  /** Sorted by target timestamp, oldest first. */
  points: ForecastPoint[];
}

const SURFACE = "#111827";
const SERIES = "#338ced";
const GRID = "#374151";
const AXIS_TEXT = "#9ca3af";
const FALLBACK_WIDTH = 320;

function intervalLabel(points: ForecastPoint[]): string {
  const levels = new Set(points.map((point) => point.confidence).filter((value) => value !== null));
  const [only] = levels;
  return levels.size === 1 && only !== null ? `${Math.round(only * 100)}% interval` : "Prediction interval";
}

function RiskMarker({ level, size = 12 }: Readonly<{ level: RiskLevel; size?: number }>) {
  return (
    <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true" className="shrink-0">
      <path d={markerPath(level, size / 2, size / 2, size / 2 - 1)} fill={RISK_COLORS[level]} />
    </svg>
  );
}

export function ForecastChart({ householdId, points }: Readonly<ForecastChartProps>) {
  const [containerRef, width] = useElementWidth<HTMLDivElement>(FALLBACK_WIDTH);
  const [activeIndex, setActiveIndex] = useState<number | null>(null);
  const height = width < 480 ? 220 : 280;

  // An index kept across a reload would point at a different half hour.
  useEffect(() => setActiveIndex(null), [points]);

  const chart = useMemo(() => buildForecastChart(points, { width, height }), [points, width, height]);
  const summary = useMemo(() => describeForecast(householdId, points), [householdId, points]);
  // Elevated levels are drawn last so that a dense run of low-risk markers cannot hide them.
  const drawOrder = useMemo(
    () =>
      chart.marks
        .map((_, index) => index)
        .sort((a, b) => RISK_LEVELS.indexOf(points[a].riskLevel) - RISK_LEVELS.indexOf(points[b].riskLevel)),
    [chart, points],
  );

  const active = activeIndex !== null && activeIndex < chart.marks.length ? chart.marks[activeIndex] : null;
  const last = points.length - 1;

  const handlePointer = (event: PointerEvent<SVGRectElement>) => {
    const x = pointerToChartX(event.clientX, event.currentTarget.ownerSVGElement?.getBoundingClientRect(), width);
    const index = nearestIndex(chart.marks.map((mark) => mark.x), x);
    setActiveIndex(index >= 0 ? index : null);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const next: Record<string, number | null> = {
      ArrowLeft: activeIndex === null ? last : Math.max(0, activeIndex - 1),
      ArrowRight: activeIndex === null ? 0 : Math.min(last, activeIndex + 1),
      Home: 0,
      End: last,
      Escape: null,
    };
    if (event.key in next && points.length > 0) {
      event.preventDefault();
      setActiveIndex(next[event.key]);
    }
  };

  return (
    <div ref={containerRef} className="w-full min-w-0">
      {/* A slider over the half hours: screen readers pass the arrow keys on and announce the value text. */}
      <div
        role="slider"
        tabIndex={0}
        aria-label="Forecast chart, one value per half hour"
        aria-orientation="horizontal"
        aria-valuemin={1}
        aria-valuemax={Math.max(1, points.length)}
        aria-valuenow={(activeIndex ?? Math.max(0, last)) + 1}
        aria-valuetext={points.length > 0 ? describePoint((active ?? chart.marks[last]).point) : "No values"}
        onKeyDown={handleKeyDown}
        className="rounded-lg bg-dark-900 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
      >
        <p data-testid="forecast-readout" className="flex min-h-[3.25rem] flex-wrap items-center gap-x-2 px-3 pt-2 text-xs text-dark-300 sm:min-h-[2.25rem] sm:text-sm">
          {active ? (
            <>
              <span>{formatForecastTime(active.point.targetTimestamp)}</span>
              <strong className="font-semibold text-white">{formatKwh(active.point.predictedKwh)} kWh</strong>
              {active.point.lowerBoundKwh !== null && active.point.upperBoundKwh !== null && (
                <span>
                  interval {formatKwh(active.point.lowerBoundKwh)}–{formatKwh(active.point.upperBoundKwh)} kWh
                </span>
              )}
              <span className="inline-flex items-center gap-1">
                <RiskMarker level={active.point.riskLevel} />
                {RISK_LABELS[active.point.riskLevel]} risk
              </span>
            </>
          ) : (
            <span className="text-dark-400">Point at the chart or use the arrow keys to read a value.</span>
          )}
        </p>

        <svg
          role="img"
          aria-label={summary}
          width={width}
          height={height}
          viewBox={`0 0 ${width} ${height}`}
          className="block max-w-full select-none"
        >
          {chart.yTicks.map((tick, index) => (
            <g key={index}>
              <line x1={chart.plot.left} x2={chart.plot.right} y1={tick.position} y2={tick.position} stroke={GRID} strokeWidth={1} />
              <text x={chart.plot.left - 6} y={tick.position} dy="0.32em" textAnchor="end" fontSize={11} fill={AXIS_TEXT}>
                {tick.label}
              </text>
            </g>
          ))}
          <text x={chart.plot.left - 6} y={chart.plot.top - 12} textAnchor="end" fontSize={11} fill={AXIS_TEXT}>
            kWh
          </text>
          {chart.xTicks.map((tick, index) => (
            <text key={index} x={tick.position} y={chart.plot.bottom + 18} textAnchor={tick.anchor} fontSize={11} fill={AXIS_TEXT}>
              {tick.label}
            </text>
          ))}

          {chart.bands.map((polygon) => (
            <polygon
              key={polygon}
              data-testid="forecast-band"
              points={polygon}
              fill={SERIES}
              fillOpacity={0.18}
              stroke={SERIES}
              strokeOpacity={0.35}
              strokeWidth={1}
            />
          ))}
          <polyline
            data-testid="forecast-line"
            points={chart.line}
            fill="none"
            stroke={SERIES}
            strokeWidth={2}
            strokeLinejoin="round"
            strokeLinecap="round"
          />
          {active && (
            <line x1={active.x} x2={active.x} y1={chart.plot.top} y2={chart.plot.bottom} stroke={AXIS_TEXT} strokeWidth={1} />
          )}
          {drawOrder.map((index) => {
            const mark = chart.marks[index];
            const isActive = index === activeIndex;
            const radius = isActive ? Math.max(mark.radius, 5) : mark.radius;
            return (
              <path
                key={index}
                data-testid="forecast-point"
                data-risk={mark.point.riskLevel}
                d={markerPath(mark.point.riskLevel, mark.x, mark.y, radius)}
                fill={RISK_COLORS[mark.point.riskLevel]}
                stroke={isActive ? "#ffffff" : SURFACE}
                strokeWidth={radius >= 3 ? 1.5 : 0}
              />
            );
          })}
          <rect
            data-testid="forecast-hit-area"
            x={chart.plot.left}
            y={0}
            width={chart.plot.right - chart.plot.left}
            height={height}
            fill="transparent"
            style={{ touchAction: "pan-y" }}
            onPointerDown={handlePointer}
            onPointerMove={handlePointer}
            onPointerLeave={(event) => {
              if (event.pointerType === "mouse") {
                setActiveIndex(null);
              }
            }}
          />
        </svg>
      </div>

      <ul className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-dark-300" aria-label="Legend">
        <li className="inline-flex items-center gap-1.5">
          <span aria-hidden="true" className="inline-block h-0.5 w-4 rounded" style={{ backgroundColor: SERIES }} />
          Prediction
        </li>
        {chart.bands.length > 0 && (
          <li className="inline-flex items-center gap-1.5">
            <span aria-hidden="true" className="inline-block h-3 w-4 rounded-sm" style={{ backgroundColor: SERIES, opacity: 0.3 }} />
            {intervalLabel(points)}
          </li>
        )}
        {RISK_LEVELS.map((level) => (
          <li key={level} className="inline-flex items-center gap-1.5">
            <RiskMarker level={level} />
            {RISK_LABELS[level]} risk
          </li>
        ))}
      </ul>

      {/* A table ignores the size limits of sr-only, so a wrapper carries the class. */}
      <div className="sr-only">
        <table>
          <caption>Forecast values of household {householdId}</caption>
          <thead>
            <tr>
              <th scope="col">Time</th>
              <th scope="col">Predicted kWh</th>
              <th scope="col">Lower bound kWh</th>
              <th scope="col">Upper bound kWh</th>
              <th scope="col">Risk level</th>
            </tr>
          </thead>
          <tbody>
            {points.map((point, index) => (
              <tr key={index}>
                <th scope="row">{formatForecastTime(point.targetTimestamp)}</th>
                <td>{formatKwh(point.predictedKwh)}</td>
                <td>{point.lowerBoundKwh === null ? "not available" : formatKwh(point.lowerBoundKwh)}</td>
                <td>{point.upperBoundKwh === null ? "not available" : formatKwh(point.upperBoundKwh)}</td>
                <td>{RISK_LABELS[point.riskLevel]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
