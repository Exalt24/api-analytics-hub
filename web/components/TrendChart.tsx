/**
 * One figure by day, as bars, with the same number of days before it drawn faintly behind. A plain SVG: no chart library,
 * and the figures themselves are in the table under it, so the drawing carries a short summary for a screen reader.
 */
type Props = {
  title: string;
  /** The days of the window, oldest first. A day with no stored figure has no bar. */
  days: string[];
  values: (number | undefined)[];
  before: (number | undefined)[];
  format: (value: number) => string;
  /** The day still being filled, drawn as an outline. */
  today?: string | null;
};

const SLOT = 10;
const HEIGHT = 60;

export function TrendChart({ title, days, values, before, format, today }: Props) {
  const top = Math.max(0, ...values.map((v) => v ?? 0), ...before.map((v) => v ?? 0));
  const tall = (v: number | undefined) => (v === undefined || top === 0 || v <= 0 ? 0 : Math.max((v / top) * HEIGHT, 1));
  const first = days[0];
  const last = days.at(-1);
  const known = values.flatMap((v, i) => (v === undefined ? [] : [{ v, day: days[i] }]));
  const best = known.reduce<{ v: number; day: string } | undefined>((a, b) => (a && a.v >= b.v ? a : b), undefined);
  const most = best ? `Most: ${format(best.v)} on ${best.day}.` : "No figures.";
  const described = (day: string, i: number) => {
    const value = values[i];
    const text = value === undefined ? "no figure" : format(value);
    return day === today ? `${day}: ${text} so far` : `${day}: ${text}`;
  };
  return (
    <figure className="trend">
      <figcaption>
        {title}
        {top > 0 ? <span className="muted">, up to {format(top)}</span> : null}
      </figcaption>
      <svg viewBox={`0 0 ${(days.length === 1 ? 7 : days.length) * SLOT} ${HEIGHT}`} preserveAspectRatio="none" role="img" aria-label={`${title} by day. ${most}`}>
        {days.map((day, i) => (
          <g key={day}>
            <title>{described(day, i)}</title>
            <rect className="trend-before" x={i * SLOT + 0.5} y={HEIGHT - tall(before[i])} width={SLOT - 1} height={tall(before[i])} />
            <rect className={day === today ? "trend-bar partial" : "trend-bar"} x={i * SLOT + 2} y={HEIGHT - tall(values[i])} width={SLOT - 4} height={tall(values[i])} />
          </g>
        ))}
      </svg>
      <div className="trend-ends muted">
        <span>{first}</span>
        {days.length > 1 ? <span>{last}</span> : null}
      </div>
    </figure>
  );
}
