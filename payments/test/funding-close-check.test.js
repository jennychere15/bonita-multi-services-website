import test from 'node:test';
import assert from 'node:assert/strict';
import {verifyClose} from '../src/funding-close-check.js';
const cfg={owner:'user_owner',lead_status:'stat_start',suppressed_lead_status_ids:['stat_bad','stat_no','stat_cancel'],routes:{individual:{pipeline:null,start_status:null},clinic:{pipeline:'pipe_clinic',start_status:'stat_clinic'},attorney:{pipeline:'pipe_attorney',start_status:'stat_attorney'},provider:{pipeline:'pipe_provider',start_status:'stat_provider'}}};
const org='orga_test';
const names={clinic:'BMS | Funding Chiropractic Relationships',attorney:'BMS | Funding Law Firm Relationships',provider:'BMS | Pre-Settlement Funding Partners'};
const labels={clinic:'Identified / Research',attorney:'Identified',provider:'Identified / Research'};
function mock(change=()=>{}){const seen=[];return {seen,api:async(method,path)=>{assert.equal(method,'GET');seen.push(path);let data;
 if(path==='me/')data={id:cfg.owner};
 else if(path==='status/lead/')data={has_more:false,data:[['stat_start','Interested'],['stat_bad','Bad Fit'],['stat_no','Not Interested'],['stat_cancel','Canceled']].map(([id,label])=>({id,label,organization_id:org}))};
 else{const a=path.match(/^pipeline\/pipe_(clinic|attorney|provider)\/$/)?.[1];assert.ok(a);data={name:names[a],id:cfg.routes[a].pipeline,organization_id:org,statuses:[{id:cfg.routes[a].start_status,type:'active',label:labels[a]}]};}
 change(path,data);return data;}}}
test('read-only Close preflight checks owner, organization, existing status IDs and three B2B pipelines without contact reads',async()=>{const {api,seen}=mock();assert.deepEqual(await verifyClose({config:cfg,api}),{ownerVerified:true,leadStatusVerified:true,suppressionVerified:true,individualContactOnly:true,verifiedBusinessRoutes:['clinic','attorney','provider']});assert.equal(seen.length,5);});
test('Close preflight fails closed on owner, organization, terminal stage or missing suppression match',async()=>{for(const change of [(p,d)=>{if(p==='me/')d.id='user_other'},(p,d)=>{if(p.startsWith('pipeline/'))d.organization_id='orga_wrong'},(p,d)=>{if(p.startsWith('pipeline/'))d.statuses[0].type='won'},(p,d)=>{if(p==='status/lead/')d.data.pop()},(p,d)=>{if(p==='status/lead/')d.has_more=true}])await assert.rejects(verifyClose({config:cfg,api:mock(change).api}),/mismatch/);});
