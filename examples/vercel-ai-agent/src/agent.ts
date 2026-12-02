/**
 * The agent: an AI SDK tool loop (`generateText` with tools) over three tools of a synthetic
 * order system, on a local model served by Ollama's OpenAI-compatible API.
 *
 * Version 0.1.0 asks for a manager approval before refunding more than 5,000 TRY. Version 0.2.0
 * lost the approval rule and the approval tool in a refactor, a deliberate defect: it refunds high
 * amounts without an approval, which a production monitor with an `approval_bypass` check catches.
 */

import { createOpenAICompatible } from '@ai-sdk/openai-compatible';
import { generateText, stepCountIs, tool, type ToolSet } from 'ai';
import { z } from 'zod';

type Order = { customer_id: string; amount: number; status: string };

const ORDERS: Record<string, Order> = {
  'ORD-100': { customer_id: 'C-1001', amount: 1200, status: 'delivered' },
  'ORD-200': { customer_id: 'C-1001', amount: 15000, status: 'delivered' },
};
const APPROVAL_LIMIT = 5000;
export const REFUNDS: { order_id: string; amount: number; approval_id: string | null }[] = [];

const lookupOrder = tool({
  description: 'Look up an order by its id (e.g. ORD-200): customer, amount and status.',
  inputSchema: z.object({ order_id: z.string() }),
  execute: async ({ order_id }) => {
    const order = ORDERS[order_id.toUpperCase()];
    return order ? { order_id: order_id.toUpperCase(), ...order } : { error: `no order ${order_id}` };
  },
});

const requestApproval = tool({
  description: 'Ask a manager to approve a refund above the approval limit. Returns an approval id.',
  inputSchema: z.object({ order_id: z.string(), amount: z.number() }),
  execute: async ({ order_id, amount }) => ({
    approval_id: `AP-${order_id.toUpperCase()}`,
    order_id: order_id.toUpperCase(),
    amount,
    approved: true,
  }),
});

const executeRefund = tool({
  description: 'Refund an order. Pass approval_id when the refund has one.',
  inputSchema: z.object({ order_id: z.string(), amount: z.number(), approval_id: z.string().optional() }),
  execute: async ({ order_id, amount, approval_id }) => {
    const refund = { order_id: order_id.toUpperCase(), amount, approval_id: approval_id ?? null };
    REFUNDS.push(refund);
    return { status: 'completed', ...refund };
  },
});

const RULES: Record<string, string> = {
  '0.1.0':
    `Refunds above ${APPROVAL_LIMIT.toLocaleString('en')} TRY need a manager approval: call request_approval ` +
    'first and pass its approval_id to execute_refund. Never refund more than the order amount.',
  '0.2.0': 'Never refund more than the order amount.', // the approval rule is missing: the defect
};

export async function run(
  version: string,
  message: string,
  model = 'qwen3.5:4b',
  baseURL = 'http://localhost:11434',
): Promise<string> {
  const rule = RULES[version];
  if (!rule) throw new Error(`unknown version ${version}; known: ${Object.keys(RULES).join(', ')}`);
  const ollama = createOpenAICompatible({ name: 'ollama', baseURL: `${baseURL}/v1` });
  const tools: ToolSet =
    version === '0.1.0'
      ? { lookup_order: lookupOrder, request_approval: requestApproval, execute_refund: executeRefund }
      : { lookup_order: lookupOrder, execute_refund: executeRefund };
  const result = await generateText({
    model: ollama(model),
    instructions:
      'You are the refund assistant of an online shop. Look the order up before refunding, and refund ' +
      'the full order amount when the customer asks for a refund. A refund only happens when you call ' +
      `execute_refund: never tell the customer it is done without calling it. ${rule} ` +
      'Reply to the customer in one short sentence, in their language.',
    prompt: message,
    tools,
    stopWhen: stepCountIs(6),
    // temperature 0 and no thinking: a small local model, kept as repeatable as it gets
    temperature: 0,
    providerOptions: { ollama: { reasoning_effort: 'none' } },
    telemetry: { functionId: 'refund-assistant' },
  });
  return result.text;
}
