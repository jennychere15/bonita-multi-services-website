// Standalone preflight: no database reads, no contact reads, no writes, no output of credentials or CRM data.
import { pathToFileURL } from 'node:url';
import { closeAdapter } from './funding.js';

const validId=(id,kind)=>typeof id==='string'&&new RegExp('^'+kind+'_[A-Za-z0-9]+$').test(id);
function must(v){if(!v)throw Error('Close identity or configuration mismatch');}
export async function verifyClose({config,api}){
  must(config&&validId(config.owner,'user')&&validId(config.lead_status,'stat')&&Array.isArray(config.suppressed_lead_status_ids)&&config.suppressed_lead_status_ids.length===3);
  const contactOnly=config.routes?.individual;
  must(contactOnly?.pipeline===null&&contactOnly.start_status===null);
  const me=await api('GET','me/');
  must(me.id===config.owner);
  const lead=await api('GET','status/lead/');
  must(Array.isArray(lead.data)&&lead.has_more===false);
  const initial=lead.data.find(s=>s.id===config.lead_status);
  must(initial?.label==='Interested'&&validId(initial.organization_id,'orga'));
  const org=initial.organization_id;
  const suppressed=config.suppressed_lead_status_ids.map(id=>lead.data.find(s=>s.id===id));
  must(suppressed.every(s=>s?.organization_id===org)&&new Set(suppressed.map(s=>s.label)).size===3&&['Bad Fit','Not Interested','Canceled'].every(l=>suppressed.some(s=>s.label===l)));
  const names={clinic:'BMS | Funding Chiropractic Relationships',attorney:'BMS | Funding Law Firm Relationships',provider:'BMS | Pre-Settlement Funding Partners'};
  const expected={clinic:'Identified / Research',attorney:'Identified',provider:'Identified / Research'};
  const checks=[];
  const pipeIds=new Set();
  for(const [audience,name] of Object.entries(names)){
    const route=config.routes[audience];
    must(route&&validId(route.pipeline,'pipe')&&validId(route.start_status,'stat')&&!pipeIds.has(route.pipeline));
    pipeIds.add(route.pipeline);
    const p=await api('GET','pipeline/'+route.pipeline+'/');
    must(p.id===route.pipeline&&p.organization_id===org&&p.name===name&&Array.isArray(p.statuses)&&p.statuses.some(s=>s.id===route.start_status&&s.type==='active'&&s.label===expected[audience]));
    checks.push(audience);
  }
  return {ownerVerified:true,leadStatusVerified:true,suppressionVerified:true,individualContactOnly:true,verifiedBusinessRoutes:checks};
}

if(process.argv[1]&&pathToFileURL(process.argv[1]).href===import.meta.url){
  try{
    if(process.env.FUNDING_MODE!=='production'||process.env.PAYMENT_MODE!=='live'||process.env.FUNDING_CLOSE_ROUTING_ENABLED==='true')throw Error('Run only in the private production operator context with routing disabled.');
    const key=process.env.FUNDING_CLOSE_API_KEY;
    if(!key)throw Error('Credential missing');
    const config=JSON.parse(process.env.FUNDING_CLOSE_CONFIG_JSON||'{}');
    const api=closeAdapter({key,fetcher:(url,opts)=>{
      const u=new URL(url);
      if(u.origin!=='https://api.close.com'||opts.method!=='GET')throw Error('Non-read operation blocked');
      return fetch(url,{...opts,redirect:'error'});
    }});
    console.log(JSON.stringify(await verifyClose({config,api})));
  }catch{console.error('Funding Close preflight failed. Check private credentials, owner and pipeline configuration; no writes were attempted.');process.exitCode=1;}
}
