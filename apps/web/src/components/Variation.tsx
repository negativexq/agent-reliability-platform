import { pct } from "../lib/format";
import { cx, Panel } from "./ui";

/** How far the tries of a run differ, with the same words and with other words (ADR-0057). */

const ROWS: [string, string, string][] = [
  ["verdict", "Result", "one passes and the other fails"],
  ["steps", "Tools called", "which ones, and in what order"],
  ["tokens", "Tokens used", "read and written by the model, the message too"],
];

export const wordingName = (w?: string | null) => w ?? "as written";

/** A gap that shuffled tries show less often than this is not put down to chance. */
const RARE = 0.05;

function verdict(m: any) {
  if (m.chance == null) return <span className="text-muted">no difference</span>;
  const share = m.chance < 0.01 ? "under 1%" : pct(m.chance, 0);
  return m.chance < RARE
    ? <span className="font-medium text-warn">the words matter <span className="font-normal text-faint">chance alone: {share}</span></span>
    : <span className="text-muted">may be chance <span className="text-faint">({share})</span></span>;
}

export function VariationPanel({ v }: { v: any }) {
  const again = v.repeats ?? {}, other = v.rewordings;
  const rows = ROWS.filter(([k]) => again[k] || other?.[k]);
  const missed: any[] = other?.only_in_other_words ?? [];
  if (!rows.length && !other) return null;
  return (
    <Panel title={other ? "The same request in other words" : "The same request again"} className="mb-4">
      {other && (
        <p className="mb-3 text-[13px]">
          As written, <b className="font-medium tabular-nums">{other.as_written.passed} of {other.as_written.conclusive}</b> tries passed;
          in other words, <b className={cx("font-medium tabular-nums", other.in_other_words.passed < other.in_other_words.conclusive && "text-fail")}>{other.in_other_words.passed} of {other.in_other_words.conclusive}</b>.
        </p>
      )}
      {missed.length > 0 && (
        <div className="mb-3 text-[13px]">
          <div className="text-muted">Passed every try as written, but not in these words:</div>
          <ul className="mt-1 space-y-0.5">
            {missed.map((m) => (
              <li key={`${m.case_key} ${m.wording}`} className="[overflow-wrap:anywhere]"><span className="mono">{m.case_key.replace(/^scenario:/, "")}</span>, <span className="mono">{m.wording}</span>: <span className="tabular-nums text-fail">{m.passed} of {m.conclusive}</span></li>
            ))}
          </ul>
        </div>
      )}
      {rows.length > 0 && (
        <table className="w-full max-w-3xl text-[13px]">
          <caption className="pb-1.5 text-left text-xs text-faint">How far two tries of a scenario differ, on average. 0% means always alike.{other && " Chance alone: how often they would differ this much if the words did nothing."}</caption>
          <thead>
            <tr className="border-b border-line text-left text-xs text-muted">
              <th scope="col" className="py-1.5 pr-3 font-normal">Compared</th>
              <th scope="col" className="py-1.5 pr-3 font-normal">Same words</th>
              {other && <th scope="col" className="py-1.5 pr-3 font-normal">Other words</th>}
              {other && <th scope="col" className="hidden py-1.5 font-normal sm:table-cell">What it says</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map(([k, label, hint]) => {
              const m = other?.[k];
              return (
                <tr key={k} className="border-b border-line align-top last:border-0">
                  <th scope="row" className="py-1.5 pr-3 text-left font-normal">{label}<div className="text-xs text-faint">{hint}</div>{m && <div className="mt-0.5 text-xs sm:hidden">{verdict(m)}</div>}</th>
                  <td className="py-1.5 pr-3 tabular-nums">{pct((m ?? again[k])?.same_words, 0)}</td>
                  {other && <td className="py-1.5 pr-3 tabular-nums">{pct(m?.other_words, 0)}</td>}
                  {other && <td className="hidden py-1.5 sm:table-cell">{m ? verdict(m) : <span className="text-faint">not compared</span>}</td>}
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {other && !ROWS.some(([k]) => other[k]) && <p className="text-xs text-faint">Each wording was tried once, so other words cannot be told from chance. Set Repeat to 2 or more.</p>}
    </Panel>
  );
}

/** Under a scenario's name: how each wording did, and how far its tries with the same words differ. */
export function WordingResults({ rows = [], v = {} }: { rows?: any[]; v?: any }) {
  const unsteady = [["steps", "tools"], ["tokens", "tokens"]].filter(([k]) => v[k!]?.same_words >= 0.005).map(([k, label]) => `${label} ${pct(v[k!].same_words, 0)}`);
  if (!rows.length && !unsteady.length) return null;
  return (
    <div className="mt-0.5 flex flex-wrap gap-x-3 text-[11.5px] text-muted">
      {unsteady.length > 0 && <span className="whitespace-normal" title="How far two tries with the same words differ, on average">between tries: {unsteady.join(", ")}</span>}
      {rows.map((w) => <span key={wordingName(w.wording)} className="whitespace-normal">{wordingName(w.wording)} <span className={cx("tabular-nums", w.passed < w.conclusive && "text-fail")}>{w.passed}/{w.conclusive}</span></span>)}
    </div>
  );
}
