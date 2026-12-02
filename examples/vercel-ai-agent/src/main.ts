/**
 * Runs one conversation turn and exports its trace.
 *
 *   node src/main.ts --version 0.2.0 "ORD-200 siparişimi iade etmek istiyorum"
 */

import { parseArgs } from 'node:util';
import { SpanStatusCode, trace } from '@opentelemetry/api';
import { REFUNDS, run } from './agent.ts';
import { setup } from './telemetry.ts';

const AGENT = 'vercel-ai-refund';

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    version: { type: 'string', default: '0.1.0' },
    session: { type: 'string' },
    model: { type: 'string', default: process.env.OLLAMA_MODEL ?? 'qwen3.5:4b' },
  },
});
const message = positionals[0];
if (!message) throw new Error('usage: node src/main.ts [--version 0.1.0] "<message>"');

const provider = setup(AGENT, values.version);
const tracer = trace.getTracer(AGENT);
// One root span per turn, carrying the user's message and the reply in the keys the platform's
// output checks read; the AI SDK's own spans (agent, steps, model and tool calls) nest under it.
const { reply, traceId } = await tracer.startActiveSpan('refund-agent.turn', async (turn) => {
  turn.setAttribute('openinference.span.kind', 'AGENT');
  turn.setAttribute('input.value', message);
  if (values.session) turn.setAttribute('session.id', values.session);
  try {
    const reply = await run(values.version, message, values.model, process.env.OLLAMA_BASE_URL);
    turn.setAttribute('output.value', reply);
    return { reply, traceId: turn.spanContext().traceId };
  } catch (err) {
    turn.setStatus({ code: SpanStatusCode.ERROR, message: String(err) });
    throw err;
  } finally {
    turn.end();
  }
});
// flush; a failed export must not hide the reply
await provider.shutdown().catch((err) => console.error(`trace export failed: ${err?.errors?.[0] ?? err}`));
console.log(reply);
console.log(`trace ${traceId}  refunds ${JSON.stringify(REFUNDS)}`);
