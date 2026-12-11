import test from 'node:test';
import assert from 'node:assert/strict';
import { summarize, createHandler } from '../summary.js';
const task = (id, completed = false) => ({ id: String(id), completed });
const response = tasks => ({ ok: true, json: async () => ({ tasks }) });
test('pagination, counts and deduplication', async () => {
  const urls = [];
  const result = await summarize({ baseUrl: 'https://example.test', token: 'private', fetchFn: async (url, options) => {
    urls.push(url.href); assert.equal(options.headers.Authorization, 'Bearer private');
    return urls.length === 1 ? response(Array.from({ length: 100 }, (_, i) => task(i, i < 20))) : response([task(99), task(100, true)]);
  } });
  assert.equal(result.total, 101); assert.equal(result.completed, 21); assert.equal(result.pending, 80);
  assert.match(urls[1], /offset=100/);
});
test('upstream and pagination failures are not published', async () => {
  await assert.rejects(summarize({ baseUrl: 'https://example.test', token: 'x', fetchFn: async () => ({ ok: false, status: 503 }) }), /503/);
  await assert.rejects(summarize({ baseUrl: 'https://example.test', token: 'x', maxPages: 1,
    fetchFn: async () => response(Array.from({ length: 100 }, (_, i) => task(i))) }), /limit/);
});
test('malformed records and unencrypted remote target rejected', async () => {
  await assert.rejects(summarize({ baseUrl: 'http://remote.test', token: 'x' }), /HTTPS/);
  await assert.rejects(summarize({ baseUrl: 'https://example.test', token: 'x', fetchFn: async () => response([{}]) }), /record/);
});
test('empty report, unique filenames and method restriction', async () => {
  const writes=[]; let code, body;
  const res={status(x){code=x;return this;},set(){return this;},json(x){body=x;return this;}};
  const handler=createHandler({getConfig:()=>({baseUrl:'https://example.test',token:'x',bucket:'b'}),fetchFn:async()=>response([]),saveReport:async(...args)=>writes.push(args)});
  await handler({method:'GET'},res); assert.equal(code,405); assert.equal(writes.length,0);
  await handler({method:'POST'},res); assert.equal(code,200); assert.equal(body.total,0);
  await handler({method:'POST'},res); assert.notEqual(writes[0][1],writes[1][1]);
});
test('storage errors cannot be reported as success', async () => {
  let code;
  const handler=createHandler({getConfig:()=>({baseUrl:'https://example.test',token:'x',bucket:'b'}),fetchFn:async()=>response([]),saveReport:async()=>{throw new Error('private');}});
  await handler({method:'POST'},{status(x){code=x;return this;},json(body){assert.ok(!JSON.stringify(body).includes('private'));}});
  assert.equal(code,502);
});
