import React from "react";

interface HistoryPoint {
  date: string;
  units: number;
}

interface ForecastPoint {
  target_date: string;
  point: number;
  q10: number;
  q90: number;
}

interface Props {
  history: HistoryPoint[];
  forecasts: ForecastPoint[];
  originDate?: string;
}

export const ForecastChart: React.FC<Props> = ({ history, forecasts, originDate }) => {
  const width = 720;
  const height = 276;
  const leftPad = 46;
  const rightPad = 18;
  const topPad = 28;
  const bottomPad = 32;

  const hTail = history.slice(-28);
  const totalPts = hTail.length + forecasts.length;
  if (totalPts === 0) {
    return <p className="kpi-meta">No chart points available for this selection.</p>;
  }

  const allVals = [
    ...hTail.map((h) => h.units),
    ...forecasts.map((f) => f.q90),
    ...forecasts.map((f) => f.point),
  ];
  const maxVal = Math.max(1, ...allVals) * 1.12;
  const plotW = width - leftPad - rightPad;
  const plotH = height - topPad - bottomPad;

  const xPos = (idx: number) => leftPad + (idx / Math.max(1, totalPts - 1)) * plotW;
  const yPos = (val: number) => topPad + plotH - (val / maxVal) * plotH;

  const histPath = hTail
    .map((h, i) => `${i === 0 ? "M" : "L"}${xPos(i).toFixed(1)},${yPos(h.units).toFixed(1)}`)
    .join(" ");

  const offset = hTail.length;
  const fcStartPoints =
    hTail.length > 0 && forecasts.length > 0
      ? [{ x: xPos(hTail.length - 1), y: yPos(hTail[hTail.length - 1].units) }]
      : [];
  const fcCoords = [
    ...fcStartPoints,
    ...forecasts.map((f, i) => ({ x: xPos(offset + i), y: yPos(f.point) })),
  ];
  const fcPath = fcCoords
    .map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`)
    .join(" ");

  const bandUpper = forecasts.map(
    (f, i) => `${xPos(offset + i).toFixed(1)},${yPos(f.q90).toFixed(1)}`
  );
  const bandLower = [...forecasts]
    .reverse()
    .map(
      (f, i) =>
        `${xPos(offset + forecasts.length - 1 - i).toFixed(1)},${yPos(f.q10).toFixed(1)}`
    );
  const bandPoints = [...bandUpper, ...bandLower].join(" ");

  const originX = hTail.length > 0 ? xPos(hTail.length - 1) : leftPad;
  const peakPt = forecasts.reduce(
    (best, cur, idx) => (cur.point > best.val ? { val: cur.point, idx } : best),
    { val: -1, idx: 0 }
  );
  const peakX = forecasts.length > 0 ? xPos(offset + peakPt.idx) : originX;
  const peakY = forecasts.length > 0 ? yPos(peakPt.val) : topPad;

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((frac) => ({
    val: Math.round(maxVal * frac),
    y: yPos(maxVal * frac),
  }));

  const firstLabel = hTail[0]?.date || forecasts[0]?.target_date || "";
  const lastLabel = forecasts[forecasts.length - 1]?.target_date || hTail[hTail.length - 1]?.date || "";

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      style={{ width: "100%", height: "auto", overflow: "visible" }}
      role="img"
      aria-label="Daily demand history and 28-day forecast with 80% prediction range"
    >
      {yTicks.map((t, i) => (
        <g key={i}>
          <line
            x1={leftPad}
            y1={t.y}
            x2={width - rightPad}
            y2={t.y}
            stroke="var(--chart-grid)"
            strokeWidth="1"
          />
          <text
            x={leftPad - 8}
            y={t.y + 4}
            textAnchor="end"
            fill="var(--outline)"
            fontSize="11"
            fontFamily="Inter, sans-serif"
          >
            {t.val}
          </text>
        </g>
      ))}

      {hTail.length > 0 && (
        <g>
          <line
            x1={originX}
            y1={topPad - 8}
            x2={originX}
            y2={height - bottomPad}
            stroke="var(--outline)"
            strokeWidth="1"
            strokeDasharray="3 3"
          />
          <rect
            x={Math.max(leftPad, Math.min(width - 120, originX - 54))}
            y={4}
            width="108"
            height="19"
            rx="4"
            fill="var(--surface-container)"
            stroke="var(--border)"
          />
          <text
            x={Math.max(leftPad + 54, Math.min(width - 66, originX))}
            y={17}
            textAnchor="middle"
            fill="var(--text)"
            fontSize="11"
            fontWeight="500"
            fontFamily="JetBrains Mono, monospace"
          >
            Origin: {originDate || hTail[hTail.length - 1]?.date}
          </text>
        </g>
      )}

      {forecasts.length > 0 && (
        <polygon points={bandPoints} fill="var(--band-fill)" fillOpacity="0.6" />
      )}

      {histPath && (
        <path d={histPath} fill="none" stroke="var(--chart-actual)" strokeWidth="2" />
      )}
      {hTail.length > 0 && (
        <circle
          cx={originX}
          cy={yPos(hTail[hTail.length - 1].units)}
          r="3.5"
          fill="var(--chart-actual)"
        />
      )}

      {fcPath && (
        <path
          d={fcPath}
          fill="none"
          stroke="var(--primary)"
          strokeWidth="2.4"
          strokeDasharray="6 4"
        />
      )}

      {forecasts.length > 0 && peakPt.val >= 0 && (
        <g>
          <circle cx={peakX} cy={peakY} r="4" fill="var(--primary)" />
          <rect
            x={Math.min(width - 104, Math.max(leftPad, peakX - 48))}
            y={Math.max(2, peakY - 26)}
            width="96"
            height="19"
            rx="4"
            fill="var(--primary-tint)"
            stroke="var(--primary)"
          />
          <text
            x={Math.min(width - 56, Math.max(leftPad + 48, peakX))}
            y={Math.max(15, peakY - 13)}
            textAnchor="middle"
            fill="var(--on-primary-tint)"
            fontSize="11"
            fontWeight="600"
            fontFamily="Inter, sans-serif"
          >
            Peak: {peakPt.val.toFixed(1)} u
          </text>
        </g>
      )}

      <text x={leftPad} y={height - 8} fill="var(--outline)" fontSize="11" fontFamily="Inter, sans-serif">
        {firstLabel}
      </text>
      <text
        x={width - rightPad}
        y={height - 8}
        textAnchor="end"
        fill="var(--outline)"
        fontSize="11"
        fontFamily="Inter, sans-serif"
      >
        {lastLabel}
      </text>
    </svg>
  );
};
