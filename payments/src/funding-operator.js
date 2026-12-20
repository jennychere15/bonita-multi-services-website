// Run only inside the approved private Render operator shell. Never attach output containing contact data to public logs.
import {openFundingStore,createFunding,closeAdapter,routeReviewed} from './funding.js';
import {readFileSync} from 'node:fs';
const [action,receipt,...flags]=process.argv.slice(2);
if(!process.env.FUNDING_DB)throw Error('Explicit isolated FUNDING_DB required');
const db=openFundingStore(process.env.FUNDING_DB),f=createFunding({db,env:process.env});
const one=()=>db.prepare('SELECT * FROM funding_inquiries WHERE receipt=?').get(receipt);
try{
 if(action==='summary'){console.log(JSON.stringify(f.summary(),null,2))}
 else if(action==='inbox'){console.log(JSON.stringify(db.prepare('SELECT receipt,received,audience,channel,state,step,lead_id,task_id,opportunity_id FROM funding_inquiries ORDER BY received DESC LIMIT 100').all(),null,2))}
 else if(action==='review'){const row=one();if(!row)throw Error('Receipt unavailable');console.log(JSON.stringify({receipt:row.receipt,received:row.received,state:row.state,contact:JSON.parse(row.payload)},null,2))}
 else if(action==='route'){
  if(process.env.FUNDING_MODE!=='production'||process.env.PAYMENT_MODE!=='live'||process.env.FUNDING_CLOSE_ROUTING_ENABLED!=='true'||!process.env.FUNDING_CLOSE_API_KEY)throw Error('Live reviewed CRM routing is disabled; no sandbox writes allowed.');
  const config=JSON.parse(process.env.FUNDING_CLOSE_CONFIG_JSON||'{}');
  const at=flags.indexOf('--lead-id');
  await routeReviewed({db,config,api:closeAdapter({key:process.env.FUNDING_CLOSE_API_KEY}),receipt,reviewed:flags.includes('--reviewed'),existingLeadId:at>=0?flags[at+1]:undefined,newReviewed:flags.includes('--new-reviewed'),opportunity:flags.includes('--opportunity')});console.log('Reviewed receipt routed; no message sent.')
 }else if(action==='close-local'&&flags.includes('--reviewed')){
  const row=one();if(!row||!['pending','routed'].includes(row.state))throw Error('Not eligible; reconcile uncertain writes before closeout');
  if(db.prepare("UPDATE funding_inquiries SET state='closed',resolved=?,step='closed by operator' WHERE receipt=? AND state IN ('pending','routed')").run(new Date().toISOString(),receipt).changes!==1)throw Error('Receipt changed; review again');console.log('Closed locally; no communication sent.');
 }else throw Error('Use summary, inbox, review <receipt>, route <receipt> --reviewed [--lead-id id | --new-reviewed] [--opportunity], or close-local <receipt> --reviewed');
}finally{db.close()}
