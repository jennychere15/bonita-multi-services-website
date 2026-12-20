import test from 'node:test';import assert from 'node:assert/strict';import {readFileSync} from 'node:fs';import vm from 'node:vm';import {randomUUID} from 'node:crypto';import {createFunding,openFundingStore} from '../src/funding.js';
const page=readFileSync(new URL('./fixtures/funding-page.html',import.meta.url),'utf8');
const script=[...page.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(s=>s.includes('const routes ='));
assert(script);assert(page.includes("mode:'disabled'"));assert(page.includes("form-action 'none'"));
class Node{
 constructor(){this.listeners={};this.dataset={};this.value='';this.disabled=false;this.checked=false;this.hidden=false;this.required=false;this.textContent='';this.options=[]}
 addEventListener(n,f){this.listeners[n]=f}setAttribute(){}focus(){}scrollIntoView(){}
 replaceChildren(...options){this.options=options;this.value=options[0]?.value||''}
 async trigger(n){return this.listeners[n]?.({preventDefault(){},altKey:false,ctrlKey:false,metaKey:false,shiftKey:false})}
}
function harness(mode,service,fail=false){
 const nodes=new Map(),n=k=>nodes.get(k)||nodes.set(k,new Node()).get(k),form=n('#fund-inquiry-form'),status=n('#fund-inquiry-status'),button=new Node();
 form.elements=Object.fromEntries(['audience','name','organization','email','phone','preferred_contact','topic','consent','website'].map(k=>[k,new Node()]));
 form.elements.preferred_contact.value='email';form.elements.organization.disabled=true;form.elements.name.required=true;form.elements.email.required=true;
 form.reportValidity=()=>!!form.elements.name.value&&!!form.elements.email.value&&(!form.elements.organization.required||!!form.elements.organization.value)&&(!form.elements.phone.required||!!form.elements.phone.value)&&form.elements.consent.checked;
 form.reset=()=>{for(const [k,v] of Object.entries(form.elements)){v.value=k==='preferred_contact'?'email':k==='topic'?v.options[0]?.value||'':'';v.checked=false}};
 form.querySelector=()=>button;form.querySelectorAll=()=>Object.values(form.elements);
 const anchors=['individual','clinic','attorney','provider'].map(a=>{const x=new Node();x.dataset.fundingAudience=a;return x});
 const calls=[];const context={window:{BMS_FUNDING_CONFIG:{mode,metricsEnabled:true,endpoint:'https://bms-provider-payments.onrender.com'}},document:{querySelector:n,querySelectorAll:()=>anchors},location:{search:'?utm_source=linkedin&gclid=not-allowed'},URL,URLSearchParams,Option:class{constructor(label,value){this.label=label;this.value=value}},AbortSignal,crypto:{randomUUID},fetch:async(url,options)=>{calls.push({url,body:JSON.parse(options.body)});if(fail&&url.endsWith('/inquiries'))return Response.json({error:'failed'},{status:503});return service.handle(new Request(url,{...options,headers:{...options.headers,origin:'https://bonitamultiservices.com'}}))}};
 vm.runInNewContext(script,context);
 return {form,status,anchors,calls,n,button};
}
const env={FUNDING_MODE:'production',PAYMENT_MODE:'live',FUNDING_INQUIRIES_ENABLED:'true',FUNDING_METRICS_ENABLED:'true',FUNDING_DEDUPE_SECRET:'only-a-fictional-test-secret-1234'};
test('approved page script submits each audience to actual Node handler, conversion counts match, no case details or gclid',async()=>{const f=createFunding({db:openFundingStore(':memory:'),env});const h=harness('live',f);for(const a of h.anchors){await a.trigger('click');const p=h.form.elements;assert.equal(p.audience.value,a.dataset.fundingAudience);p.name.value='Sample Person';p.email.value=a.dataset.fundingAudience+'@example.org';p.organization.value=p.organization.disabled?'':'Sample Organization';p.consent.checked=true;await h.form.trigger('submit');assert.match(h.status.textContent,/BMS received your contact request/)}
 const records=h.calls.filter(x=>x.url.endsWith('/inquiries'));assert.equal(records.length,4);for(const {body} of records){assert.equal(body.channel,'linkedin');assert.equal(body.consent_version,'funding-contact-v1');assert(!Object.hasOwn(body,'case_type'));assert(!Object.hasOwn(body,'gclid'))}
 assert.equal(f.summary().counts.filter(x=>x.event.startsWith('accepted_')).reduce((sum,x)=>sum+x.count,0),4);
 assert.equal(f.summary().counts.find(x=>x.event==='page_view').count,1);
 assert.equal(f.summary().counts.find(x=>x.event==='inquiry_open').count,4);
});
test('preview and disabled config never submit; user-facing failure is not a conversion',async()=>{const f=createFunding({db:openFundingStore(':memory:'),env});const h=harness('preview',f);await h.anchors[0].trigger('click');Object.assign(h.form.elements.name,{value:'Sample Person'});h.form.elements.email.value='x@example.org';h.form.elements.consent.checked=true;await h.form.trigger('submit');assert.match(h.status.textContent,/NOT sent or saved/);assert.equal(h.calls.length,0);
 const inactive=harness('disabled',f);assert.equal(inactive.calls.length,0);assert.equal(inactive.anchors[0].listeners.click,undefined);
 const bad=harness('live',f,true);await bad.anchors[0].trigger('click');bad.form.elements.name.value='Sample Person';bad.form.elements.email.value='x@example.org';bad.form.elements.consent.checked=true;await bad.form.trigger('submit');assert.match(bad.status.textContent,/could not confirm receipt/);assert.equal(f.summary().counts.filter(x=>x.event.startsWith('accepted_')).length,0);
});
