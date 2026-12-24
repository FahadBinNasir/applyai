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
const runCode=(name,input)=>{
 const w=require('./'+name+'.json');
 assert.equal(w.active,false);
 for(const [index,node] of w.nodes.entries()){
   assert.match(node.type,/^n8n-nodes-base\.(webhook|code|scheduleTrigger|httpRequest)$/);
   assert(!node.credentials);
   if(index)assert.equal(w.connections[w.nodes[index-1].name].main[0][0].node,node.name);
   if(node.type.endsWith('webhook'))assert.equal(node.parameters.authentication,'headerAuth');
   if(node.type.endsWith('httpRequest')){
     assert.equal(node.parameters.genericAuthType,'httpHeaderAuth');
     assert.equal(node.parameters.options.redirect.redirect.followRedirects,false);
     assert.equal(node.parameters.url,'http://apply_app:8080/api/discovery/'+(name==='alerts'?'import-alert':'metrics'));
   }
 }
 return new Function('$input',w.nodes.find(n=>n.type.endsWith('.code')).parameters.jsCode)({first:()=>({json:input})});
};
const sources={pintern:'3 checked · 0 failed · '+stamp,internpools:'4 checked · 0 failed · '+stamp};
assert.equal(runCode('health',{sources,counts:{}})[0].json.health.length,2);
assert.throws(()=>runCode('health',{sources,counts:{},waha:{state:'disconnected'}}));
assert.throws(()=>runCode('health',{sources:{...sources,pintern:'1 checked · 2 failed · '+stamp},counts:{}}));
assert.equal(runCode('notifications',{counts:{new:2,approved:1}})[0].json.pending,2);
assert.equal(runCode('alerts',{body:{text:'https://pintern.net/job/a/ https://pintern.net/job/a/ https://internpools.com/post/x https://example.org/ref'}}).length,2);
assert.equal(runCode('followups',{body:{items:[{id:1,due:'2020-01-01',status:'submitted'},{id:2,due:'2020-01-01',status:'new'}]}}).length,1);
console.log('All five offline workflow checks passed');
