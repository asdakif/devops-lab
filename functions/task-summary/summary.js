import { randomUUID } from 'node:crypto';

// Inject IO so failure paths can be tested without cloud credentials.
export async function summarize({ baseUrl, token, fetchFn = fetch, maxPages = 1000, now = () => new Date() }) {
  const url = new URL(baseUrl);
  if (url.protocol !== 'https:' && !['localhost', '127.0.0.1'].includes(url.hostname)) {
    throw new Error('HTTPS is required for the remote API');
  }
  const startedAt = now().toISOString();
  const seen = new Set();
  let completed = 0;
  for (let page = 0; page < maxPages; page++) {
    const response = await fetchFn(new URL(`/tasks?limit=100&offset=${page * 100}`, url), {
      headers: { Authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(10000), redirect: 'error',
    });
    if (!response.ok) throw new Error(`API returned HTTP ${response.status}`);
    const body = await response.json();
    if (!Array.isArray(body.tasks)) throw new Error('Invalid API response');
    for (const task of body.tasks) {
      if (typeof task.id !== 'string' || typeof task.completed !== 'boolean') throw new Error('Invalid task record');
      if (!seen.has(task.id)) { seen.add(task.id); if (task.completed) completed++; }
    }
    if (body.tasks.length < 100) {
      return { schemaVersion: 1, startedAt, finishedAt: now().toISOString(), total: seen.size,
        completed, pending: seen.size - completed, pages: page + 1,
        consistency: 'Best-effort paginated view; concurrent updates can change membership.' };
    }
  }
  throw new Error('Pagination limit reached; report was not published');
}

export function createHandler({ getConfig, saveReport, fetchFn = fetch, now = () => new Date() }) {
  return async (req, res) => {
    if (req.method !== 'POST') return res.status(405).set('Allow', 'POST').json({ error: 'Use POST' });
    try {
      const { baseUrl, token, bucket } = getConfig();
      if (!baseUrl || !token || !bucket) throw new Error('Missing function configuration');
      const report = await summarize({ baseUrl, token, fetchFn, now });
      const object = `reports/tasks-${now().toISOString().replace(/[:.]/g, '-')}-${randomUUID()}.json`;
      await saveReport(bucket, object, report);
      return res.status(200).json({ bucket, object, ...report });
    } catch {
      // Do not log upstream bodies, URLs with credentials, or configuration values.
      console.error(JSON.stringify({ event: 'summary_failed' }));
      return res.status(502).json({ error: 'Summary generation failed; no successful report was returned.' });
    }
  };
}
