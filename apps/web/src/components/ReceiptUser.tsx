import { Fragment } from "react";

const agentName = (id: unknown) => String(id ?? "").replace(/^\w+:\/\//, "");

/** Who a tool call was for, as its receipt says (ADR-0034). Only a token the gateway verified proves it; a name in a header is
 * the agent's word, and so is one from a gateway that verifies no users. */
export function ReceiptUser({ sub, reason, className = "" }: { sub?: any; reason?: string | null; className?: string }) {
  if (sub?.verified) {
    const scope = sub.scope?.length ? `, scope ${sub.scope.join(" ")}` : ", no scope";
    return <span className={`${reason?.startsWith("subject_") ? "text-muted" : "text-pass"} ${className}`} title={`A token the gateway verified names the user: issuer ${sub.iss}, agent ${[sub.actor, ...(sub.delegation ?? [])].join(", with rights from ")}${scope}. ${sub.proof_key ? "The caller proved that it holds the key the token was made for." : "The token is not bound to a key, so whoever had it could send it."} The receipt keeps the user as a keyed hash.`}>user verified{sub.delegation?.length ? <span className="text-muted">, by {agentName(sub.actor)}</span> : null}</span>;
  }
  if (sub?.end_user)
    return <span className={`text-warn ${className}`} title="The agent said who this call was for. No token proved it, so do not read the receipt as evidence of the user.">user not verified</span>;
  if (sub?.verified === false)
    return <span className={`text-muted ${className}`} title="The call came without a token and without a name: the receipt does not say who it was for.">no user named</span>;
  return null;
}

/** Why the gateway did not simply allow a call: the policy's rule, with the whole reason on hover. */
export function RefusalRule({ decision, reason }: { decision?: string | null; reason?: string | null }) {
  const rule = decision && decision !== "ALLOW" ? /^([\w:.-]+): /.exec(reason ?? "")?.[1] : null;
  if (!rule) return null;
  const parts = rule.split("_"); // may break after an underscore, so a narrow table keeps its columns
  return <span className="mono text-muted" title={reason ?? undefined}>{parts.map((p, i) => <Fragment key={i}>{i > 0 && <>_<wbr /></>}{p}</Fragment>)}</span>;
}
