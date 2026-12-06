/* SPDX-License-Identifier: AGPL-3.0-only */
import assert from "node:assert/strict";
import { test } from "node:test";
import {DatabaseSync} from "node:sqlite";
import {readFileSync} from "node:fs";
import {randomBytes,createHmac} from "node:crypto";
import worker from "./worker.mjs";

function setup(){
 const sqlite=new DatabaseSync(":memory:");
 sqlite.exec(readFileSync(new URL("./drizzle/0000_bridge.sql",import.meta.url),"utf8"));
 const DB={prepare(query){ const st=sqlite.prepare(query); const bind=(...a)=>({
  first:async()=>st.get(...a),all:async()=>({results:st.all(...a)}),run:async()=>({meta:st.run(...a)})
 });return {...bind(),bind};}};
 const master=randomBytes(32).toString("base64"), bridge=randomBytes(32).toString("hex");
 const webhookKey=randomBytes(32);
 const env={DB,ASTRDOT_OWNER_ID:"owner-test",ASTRDOT_MASTER_KEY:master,ASTRDOT_BRIDGE_TOKEN:bridge};
 const call=async(path,{input,owner,token,method=input===undefined?"GET":"POST"}={})=>{
  const headers={"content-type":"application/json"};
  if(owner)headers["oai-authenticated-user-id"]=owner;
  if(token)headers.authorization="Bearer "+token;
  const response=await worker.fetch(new Request("https://private.invalid"+path,{method,headers,...(input===undefined?{}:{body:JSON.stringify(input)})}),env);
  return [response.status,await response.json()];
 };
 const rpc=(method,params,owner="owner-test")=>call("/mcp",{input:{jsonrpc:"2.0",id:1,method,params},owner});
 const inbound=(input,token=bridge)=>call("/bridge/inbound",{input,token});
 const subscribe=(url="https://connectors.api.openai.com/example")=>rpc("events/subscribe",{name:"chat.mention.created",arguments:{},delivery:{mode:"webhook",url,secret:"whsec_"+webhookKey.toString("base64")}});
 return {sqlite,rpc,bridge,inbound,subscribe,call,webhookKey};
}
const id="mock_0123456789abcdef", group="group_123456789abcdef",sender="sender_123456789abcdef";
const mention={id,group,sender,text:"Test content",history:[{sender,text:"One buffered group line"}]};

test("authenticate both sides, validate origin and enforce no subscription fail-closed",async()=>{
 const s=setup();
 assert.equal((await s.rpc("tools/list",{},"other"))[0],403);
 assert.equal((await s.inbound(mention,"wrong"))[0],401);
 assert.equal((await s.inbound({...mention,destination:"another-group"}))[0],400);
 assert.equal((await s.inbound(mention))[0],409);
 assert.equal((await s.subscribe("https://connectors.api.openai.com.example/path"))[1].error.code,-32015);
});

test("signed nonce only wake, dedupe, encrypted text, origin-bound one reply, expiry and ack",async(t)=>{
 const s=setup(),events=[];
 t.mock.method(globalThis,"fetch",async(url,options)=>{
  assert.equal(new URL(url).origin,"https://connectors.api.openai.com");
  assert.equal(options.redirect,"manual");
  const h=options.headers, value=[h["webhook-id"],h["webhook-timestamp"],options.body].join(".");
  assert.equal(h["webhook-signature"],"v1,"+createHmac("sha256",s.webhookKey).update(value).digest("base64"));
  const b=JSON.parse(options.body);events.push(b);
  return Response.json(b.challenge?{challenge:b.challenge}:{received:true});
 });
 assert.ok((await s.subscribe())[1].result.id);
 assert.deepEqual(await s.inbound(mention),[202,{status:"callback_accepted"}]);
 assert.deepEqual(await s.inbound(mention),[202,{status:"duplicate"}]);
 assert.equal(events.length,2);
 assert.deepEqual(events[1].data,{id});
 const pending=s.sqlite.prepare("SELECT request FROM turns WHERE id=?").get(id).request;
 assert.ok(!pending.includes(mention.text));
 const parsed=async(name,args)=>{
  const j=(await s.rpc("tools/call",{name,arguments:args}))[1];
  return j.result ? JSON.parse(j.result.content[0].text):j.error;
 };
 assert.deepEqual(await parsed("astrdot_read_mention",{id}),mention);
 assert.equal((await parsed("astrdot_reply",{id,text:"answer",destination:"other"})).code,-32602);
 assert.deepEqual(await parsed("astrdot_reply",{id,text:"answer"}),{status:"queued"});
 assert.deepEqual(await parsed("astrdot_reply",{id,text:"new text"}),{status:"existing_or_expired"});
 assert.deepEqual((await s.call("/bridge/replies",{token:s.bridge}))[1],{replies:[{id,text:"answer"}]});
 await s.call("/bridge/ack",{input:{id},token:s.bridge});
 assert.deepEqual((await s.call("/bridge/replies",{token:s.bridge}))[1],{replies:[]});
 assert.deepEqual(await parsed("astrdot_read_mention",{id}),{status:"not_pending"});
 const second={...mention,id:id+"test"};
 assert.equal((await s.inbound(second))[0],202);
 s.sqlite.prepare("UPDATE turns SET drop_at=0 WHERE id=?").run(second.id);
 assert.deepEqual(await parsed("astrdot_read_mention",{id:second.id}),{status:"not_pending"});
});
