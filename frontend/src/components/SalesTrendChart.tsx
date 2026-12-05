import React from "react";

interface TrendPoint {
  date: string;
  units: number;
  estimated_revenue?: number;
}

export const SalesTrendChart: React.FC<{ data: TrendPoint[] }> = ({ data }) => {
  const slice = data.slice(-45);
  if (!slice.length) {
    return <p className="kpi-meta">No sales trend data available yet.</p>;
  }

  const width = 720;
  const height = 230;
  const leftPad = 46;
  const rightPad = 16;
  const topPad = 18;
  const bottomPad = 28;
  const plotW = width - leftPad - rightPad;
  const plotH = height - topPad - bottomPad;

  const maxVal = Math.max(1, ...slice.map((d) => d.units)) * 1.12;
  const xPos = (i: number) => leftPad + (i / Math.max(1, slice.length - 1)) * plotW;
  const yPos = (v: number) => topPad + plotH - (v / maxVal) * plotH;

  const linePath = slice
    .map((d, i) => `${i === 0 ? "M" : "L"}${xPos(i).toFixed(1)},${yPos(d.units).toFixed(1)}`)
    .join(" ");

  const areaPath = `${linePath} L${xPos(slice.length - 1).toFixed(1)},${(topPad + plotH).toFixed(1)} L${leftPad},${(topPad + plotH).toFixed(1)} Z`;

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      style={{ width: "100%", height: "auto" }}
      role="img"
      aria-label="Daily sales trend"
    >
      {[0, 0.5, 1].map((frac, idx) => {
        const y = yPos(maxVal * frac);
        return (
          <g key={idx}>
            <line x1={leftPad} y1={y} x2={width - rightPad} y2={y} stroke="var(--chart-grid)" strokeWidth="1" />
            <text x={leftPad - 8} y={y + 4} textAnchor="end" fill="var(--outline)" fontSize="11">
              {Math.round(maxVal * frac)}
            </text>
          </g>
        );
      })}
      <path d={areaPath} fill="var(--band-fill)" fillOpacity="0.35" />
      <path d={linePath} fill="none" stroke="var(--primary)" strokeWidth="2.2" />
      <text x={leftPad} y={height - 6} fill="var(--outline)" fontSize="11">
        {slice[0].date}
      </text>
      <text x={width - rightPad} y={height - 6} textAnchor="end" fill="var(--outline)" fontSize="11">
        {slice[slice.length - 1].date}
      </text>
    </svg>
  );
};
