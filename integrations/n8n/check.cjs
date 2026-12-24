const assert = require('node:assert/strict');
const graph = require('./discovery.json');
assert.equal(graph.active, false);
const [schedule, read, summary] = graph.nodes;
assert.deepEqual(graph.nodes.map(n => n.type), ['scheduleTrigger', 'httpRequest', 'code'].map(n => 'n8n-nodes-base.' + n));
for (const [a, b] of [[schedule, read], [read, summary]]) {
  assert.equal(graph.connections[a.name].main[0][0].node, b.name);
}
assert.equal(read.parameters.method, 'GET');
assert.equal(read.parameters.genericAuthType, 'httpHeaderAuth');
assert.equal(read.parameters.options.redirect.redirect.followRedirects, false);
assert.equal(read.credentials, undefined);
assert.equal(new URL(read.parameters.url).pathname, '/api/discovery/metrics');
const run = new Function('$input', summary.parameters.jsCode);
const evaluate = json => run({first: () => ({json})})[0].json;
const stamp = new Date().toISOString().slice(0,16).replace('T',' ') + ' UTC';
const result = evaluate({counts:{prepared:2,new:1},sources:{pintern:'4 checked · '+stamp,internpools:'1 checked · '+stamp}});
assert.equal(result.total,3);
assert.equal(result.needsReview,false);
const bad = evaluate({counts:{},sources:{pintern:'3 checked · 2020-01-01 03:00 UTC',internpools:'retry needed'}});
assert.deepEqual(bad.health.map(h=>h.state),['stale','check']);
assert.equal(bad.needsReview,true);
assert.throws(()=>evaluate({counts:{new:-1},sources:{}}));
console.log('Digest checks passed');
