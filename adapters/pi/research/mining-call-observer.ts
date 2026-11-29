/** Bounded observations of the existing Pi call; never a second transport. */
import { createHash, randomUUID } from 'node:crypto';

export const MAX_MINING_OBSERVATION_BYTES = 384 * 1024;
const CAPTURE_BYTES = MAX_MINING_OBSERVATION_BYTES - 16 * 1024;
const stable = (value: any): any => Array.isArray(value) ? value.map(stable)
  : value && typeof value === 'object' ? Object.fromEntries(Object.keys(value).sort().map(key => [key, stable(value[key])])) : value;
const hashObject = (value: any) => createHash('sha256').update(JSON.stringify(stable(value))).digest('hex');
const object = (value: any) => value !== null && typeof value === 'object' && !Array.isArray(value);

/** No header, credential, URL parameter, provider error or thinking text is retained. */
export function createMiningCallObserver(source: number, shard: number, delegate: typeof fetch = globalThis.fetch) {
  const started = performance.now();
  let sealed = false, retainedBytes = 0;
  const observation: any = {
    schema: 'research-mining-call-observation/v1', scope: 'sdk_call_observation',
    call_id: randomUUID(), source, shard, duration_ms: 0, outcome: 'model_error',
    payloads: [], attempts: [], provider_events: [], result: null, capture_limited: false,
  };
  const limited = () => { if (!sealed) observation.capture_limited = true; };
  const text = (value: any, maximum = 96 * 1024): string | null => {
    if (value === undefined || value === null) return null;
    if (typeof value === 'string' && Buffer.byteLength(value) <= maximum) return value;
    limited(); return null;
  };
  const retain = (value: any, reserve = 0): any => {
    try {
      const encoded = JSON.stringify(value), size = Buffer.byteLength(encoded) + reserve + 1;
      if (retainedBytes + size > CAPTURE_BYTES) { limited(); return null; }
      retainedBytes += size;
      return JSON.parse(encoded);
    } catch { limited(); return null; }
  };
  const append = (target: any[], value: any, reserve = 0, maximum = 8192) => {
    if (target.length >= maximum) { limited(); return null; }
    const saved = retain(value, reserve);
    if (saved !== null) target.push(saved);
    return saved;
  };

  function payloadProjection(value: any) {
    let omitted = 0;
    const omit = (count = 1) => { omitted += count; };
    const payload: any = {};
    const extra = (value: any, allowed: string[]) => {
      for (const [key, item] of Object.entries(value)) if (item !== undefined && !allowed.includes(key)) omit();
    };
    const numeric = new Set(['max_tokens', 'max_completion_tokens', 'temperature', 'top_p', 'top_k', 'min_p',
      'repeat_penalty', 'frequency_penalty', 'presence_penalty', 'seed', 'n']);
    if (!object(value)) { omit(); return { payload, omitted_fields: omitted }; }
    for (const [key, item] of Object.entries(value)) {
      if (item === undefined) continue;
      if (numeric.has(key)) {
        if (typeof item === 'number' && Number.isFinite(item)) payload[key] = item; else omit();
      } else if (['model', 'reasoning_effort'].includes(key)) {
        if (typeof item === 'string' && Buffer.byteLength(item) <= 1024) payload[key] = item; else omit();
      } else if (['stream', 'store'].includes(key)) {
        if (typeof item === 'boolean') payload[key] = item; else omit();
      } else if (key === 'messages' && Array.isArray(item) && item.length <= 8) {
        payload.messages = [];
        for (const message of item) {
          if (!object(message) || typeof message.role !== 'string' || message.role.length > 32) { omit(); continue; }
          extra(message, ['role', 'content']);
          const projected: any = { role: message.role };
          if (typeof message.content === 'string' && Buffer.byteLength(message.content) <= 96 * 1024)
            projected.content = message.content;
          else if (Array.isArray(message.content) && message.content.length <= 8) {
            projected.content = [];
            for (const part of message.content) {
              if (!object(part) || part.type !== 'text' || typeof part.text !== 'string'
                  || Buffer.byteLength(part.text) > 96 * 1024) { omit(); continue; }
              extra(part, ['type', 'text']); projected.content.push({ type: 'text', text: part.text });
            }
          } else { omit(); continue; }
          payload.messages.push(projected);
        }
      } else if (key === 'stream_options' || key === 'chat_template_kwargs') {
        if (!object(item)) { omit(); continue; }
        const allowed = key === 'stream_options' ? ['include_usage'] : ['enable_thinking', 'preserve_thinking'];
        extra(item, allowed);
        payload[key] = {};
        for (const field of allowed) if (item[field] !== undefined) {
          if (typeof item[field] === 'boolean') payload[key][field] = item[field]; else omit();
        }
      } else if (key === 'tools' && Array.isArray(item) && item.length === 0) payload.tools = [];
      else if (key === 'tool_choice' && item === 'none') payload.tool_choice = 'none';
      else omit();
    }
    return { payload, omitted_fields: omitted };
  }

  const options = {
    onPayload(value: any) {
      if (sealed) return undefined;
      try {
        const projected = payloadProjection(value);
        if (projected.omitted_fields) limited();
        append(observation.payloads, { sha256: hashObject(value), payload_json: JSON.stringify(stable(projected.payload)),
          omitted_fields: projected.omitted_fields }, 0, 32);
      } catch { limited(); }
      // Returning a replacement here would change the actual SDK request.
      return undefined;
    },
    async fetch(input: any, init?: any) {
      let attempt: any = null;
      if (!sealed) {
        try {
          const raw = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
          const url = new URL(raw);
          const method = init?.method ?? (typeof input === 'object' ? input.method : undefined) ?? 'GET';
          const route = url.origin + url.pathname;
          if (typeof method !== 'string' || method.length > 16 || route.length > 4096
              || !['http:', 'https:'].includes(url.protocol) || observation.attempts.length >= 32) limited();
          else attempt = append(observation.attempts, { method, url_sha256: createHash('sha256').update(raw).digest('hex'),
            route, status: null, content_type: null, outcome: 'pending' }, 256);
        } catch { limited(); }
      }
      try {
        const response = await delegate(input, init);
        if (!sealed && attempt) {
          attempt.status = response.status;
          const media = response.headers.get('content-type')?.split(';', 1)[0].trim().toLowerCase() ?? null;
          attempt.content_type = media && /^[a-z0-9!#$&^_.+-]+\/[a-z0-9!#$&^_.+-]+$/.test(media) && media.length <= 127 ? media : null;
          attempt.outcome = 'response';
        }
        // The SDK receives the identical Response. Its body, reader, backpressure,
        // retry policy and cancellation semantics belong to the SDK exclusively.
        return response;
      } catch (error) {
        if (!sealed && attempt) attempt.outcome = (init?.signal ?? input?.signal)?.aborted ? 'aborted' : 'transport_error';
        throw error;
      }
    },
    onProviderStreamEvent(value: any) {
      if (sealed) return;
      if (!object(value) || !Array.isArray(value.choices) || value.choices.length > 8) { limited(); return; }
      const choices = [];
      for (const choice of value.choices) {
        if (!object(choice) || !Number.isInteger(choice.index) || choice.index < 0) { limited(); continue; }
        const delta = object(choice.delta) ? choice.delta : {};
        const tools = delta.tool_calls, legacy = delta.function_call;
        if (tools != null && !Array.isArray(tools) || legacy != null && !object(legacy)) limited();
        choices.push({ index: choice.index, content: text(delta.content), finish_reason: text(choice.finish_reason, 64),
          tool_calls: (Array.isArray(tools) ? tools.length > 0 : tools != null)
            || (object(legacy) ? Object.keys(legacy).length > 0 : legacy != null) });
      }
      append(observation.provider_events, { id: text(value.id, 1024), model: text(value.model, 1024), choices });
    },
  };

  function seal(outcome: 'returned' | 'model_error' | 'cancelled' | 'deadline', result: any = null) {
    if (sealed) throw new Error('Mining call observation is already sealed.');
    if (result !== null) {
      if (!object(result) || !Array.isArray(result.content) || result.content.length > 128
          || !['provider', 'model', 'api', 'stopReason'].every(key => typeof result[key] === 'string' && result[key].length <= 1024)) limited();
      else {
        const content = [];
        for (const part of result.content) {
          if (!object(part) || typeof part.type !== 'string' || part.type.length > 64) { limited(); continue; }
          if (part.type === 'text') {
            const value = text(part.text);
            if (value !== null) content.push({ type: 'text', text: value }); else limited();
          } else content.push({ type: part.type });
        }
        observation.result = retain({ provider: result.provider, model: result.model, api: result.api,
          responseModel: text(result.responseModel, 1024), responseId: text(result.responseId, 1024), stopReason: result.stopReason, content });
      }
    }
    observation.outcome = outcome;
    observation.duration_ms = Math.max(0, Math.round(performance.now() - started));
    // Detach once before publication. Late fetch/event/result settlement must not
    // mutate this record or produce a second receipt after cancellation wins.
    sealed = true;
    const snapshot = JSON.parse(JSON.stringify(observation));
    if (Buffer.byteLength(JSON.stringify(snapshot)) > MAX_MINING_OBSERVATION_BYTES) {
      snapshot.capture_limited = true;
      snapshot.payloads = []; snapshot.attempts = []; snapshot.provider_events = []; snapshot.result = null;
    }
    return snapshot;
  }
  return { options, seal };
}
