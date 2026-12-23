'use strict';
const holidayDates=new Set(["2026-12-23","2026-12-24","2026-12-25","2026-12-30","2026-12-31","2027-01-01"]);
 const holidayNotice="Holiday Operating Hours: Bonita Multi-Services LLC and Quick Notary Public LLC will be closed December 23–25, December 30–31, and January 1 in observance of the holiday season. We will be open December 28–29 from 10 AM to 4 PM and resume our regular business hours on Monday, January 4, 2027. Thank you for your continued support. We wish you and your family a Merry Christmas and a prosperous New Year!";
 const holidayAck="Thank you for contacting us. Our office is currently closed for the holidays. You are welcome to submit your inquiry or request an appointment for our next available business day. We look forward to assisting you and wish you a wonderful holiday season!";
 const holidayToday=()=>{const p=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());const part=t=>p.find(x=>x.type===t).value;return part('year')+'-'+part('month')+'-'+part('day');};
 const isHolidayNoticePeriod=()=>holidayToday()>='2026-12-23'&&holidayToday()<='2027-01-03';

 if(isHolidayNoticePeriod()){const notice=document.createElement('aside');notice.setAttribute('role','note');notice.style.cssText='background:#fff5d8;color:#172943;border:1px solid #e2c775;padding:0.9rem 1.1rem;line-height:1.5;text-align:center;margin:0;';notice.textContent=holidayNotice;const header=document.querySelector('header');if(header)header.after(notice);else document.body.prepend(notice);}

const api='https://bms-provider-payments.onrender.com/api/room/';
const f=document.getElementById('room-form'),plan=f.elements.Plan,start=f.elements.Start,hours=f.elements.Hours,date=f.elements.Date;
const status=document.createElement('p');status.setAttribute('role','status');status.setAttribute('aria-live','polite');f.prepend(status);
const availability=document.createElement('p');availability.setAttribute('aria-live','polite');f.querySelector('.bms-form-note').before(availability);
let busy=[],requestSequence=0,available=false,sending=false,submitted=false,paymentReady=false;
const label=h=>(h%12||12)+':00 '+(h<12?'AM':'PM');
const selected=()=>({start:plan.value==='day'?360:Number(start.value)*60,end:plan.value==='day'?1080:(Number(start.value)+Number(hours.value))*60});
const overlaps=(s,e)=>busy.some(b=>b.start<e&&b.end>s);
for(let h=6;h<=16;h++)start.add(new Option(label(h),h));
function update(){
 const day=plan.value==='day';start.disabled=day;hours.disabled=day;
 if(day){start.value='6';hours.replaceChildren(new Option('Full day — 12 hours','12'));}
 else{const old=Number(hours.value)||2;hours.replaceChildren();for(let h=2;h<=18-Number(start.value);h++)hours.add(new Option(h+' hours',h));hours.value=String(Math.min(old,18-Number(start.value)));}
 const s=selected(),cost=day?165:45*Number(hours.value);document.getElementById('room-total').textContent='$'+cost+' room rental · '+label(s.start/60)+'–'+label(s.end/60)+' Eastern'+(!day&&cost>165?' · Full-day option available for $165':'');
 const holidayBlocked=holidayDates.has(date.value);
 const blocked=holidayBlocked||(available&&overlaps(s.start,s.end));
 if(holidayBlocked){availability.textContent='Closed for the holidays. Please choose a different date for your meeting room reservation.';}
 else if(blocked){availability.textContent='This time overlaps an existing reservation or internal room use. Please choose a different time.';}
 else if(available){availability.textContent=busy.length?'Reserved / held times: '+busy.map(b=>label(b.start/60)+'–'+label(b.end/60)).join(', ')+'. Your selected time is currently open, subject to BMS confirmation.':'No reserved times for this date. Your selected time is currently open, subject to BMS confirmation.';}
 f.querySelector('button[type=submit]').disabled=sending||blocked||submitted;
 if(!sending&&!submitted)f.querySelector('button[type=submit]').textContent='Request this reservation';
}
async function checkAvailability(){
 const seq=++requestSequence;available=false;paymentReady=false;busy=[];
 if(!date.value){availability.textContent='Select a date to check the room calendar.';update();return;}
 if(holidayDates.has(date.value)){date.setCustomValidity('Closed for the holidays. Please choose another date.');update();return;}date.setCustomValidity('');
 availability.textContent='Checking the room calendar…';update();
 try{const r=await fetch(api+'availability?date='+encodeURIComponent(date.value),{signal:AbortSignal.timeout(10000)});if(!r.ok)throw Error();const j=await r.json();if(seq!==requestSequence)return;busy=j.busy;paymentReady=j.paymentReady===true;available=true;update();}
 catch{if(seq!==requestSequence)return;availability.textContent='The live calendar is temporarily unavailable. You can still request a time for BMS to verify.';}
}
plan.addEventListener('change',update);start.addEventListener('change',update);hours.addEventListener('change',update);date.addEventListener('change',checkAvailability);date.addEventListener('input',()=>date.setCustomValidity(''));
document.querySelectorAll('[data-plan]').forEach(a=>a.addEventListener('click',()=>{plan.value=a.dataset.plan;update();}));
f.addEventListener('submit',async e=>{
 e.preventDefault();if(holidayDates.has(date.value)){date.setCustomValidity('Closed for the holidays. Please choose another date.');update();f.reportValidity();return;}if(sending||!f.reportValidity())return;
 if(date.value<todayEastern){date.setCustomValidity('Please choose today or a future date.');f.reportValidity();return;}
 const s=selected();if(available&&overlaps(s.start,s.end)){update();return;}
 const data=new FormData(f),payload={payNow:false,date:date.value,plan:plan.value,start:s.start,hours:plan.value==='day'?12:Number(hours.value),guests:Number(data.get('Guests')),name:data.get('Name'),email:data.get('Email'),phone:data.get('Phone'),notes:[data.get('Company')?'Company: '+data.get('Company'):'',data.get('Requests')||''].filter(Boolean).join('\n'),consent:f.querySelector('input[type=checkbox]').checked};
 sending=true;update();status.textContent='Sending your reservation request…';document.getElementById('room-result').hidden=true;
 try{const r=await fetch(api+'requests',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:AbortSignal.timeout(15000)});const j=await r.json();if(!r.ok)throw Error(j.error||'The request could not be sent.');if(j.checkoutUrl){const checkout=new URL(j.checkoutUrl);if(checkout.protocol!=='https:'||checkout.hostname!=='checkout.stripe.com')throw Error('Payment link could not be verified. Please contact BMS.');submitted=true;status.textContent='Your time is temporarily held. Opening secure Stripe checkout…';window.location.assign(checkout.href);return;}submitted=true;status.textContent='Request received. Reference: '+j.id+'. BMS will review availability and contact you with payment instructions. This is not yet a confirmed reservation.'+(holidayDates.has(holidayToday())?' '+holidayAck:'');f.querySelector('button[type=submit]').textContent='Request received';}
 catch(error){status.textContent='We could not confirm online submission. '+error.message+' If you already received an acknowledgment, please do not submit again. Otherwise, use the email option below.';const lines=['BMS PRIVATE MEETING ROOM — AVAILABILITY REQUEST','Date: '+payload.date,'Time: '+label(s.start/60)+'–'+label(s.end/60)+' Eastern','Room rental: $'+(payload.plan==='day'?165:45*payload.hours),'Guests: '+payload.guests,'Name: '+payload.name,'Email: '+payload.email,'Phone: '+payload.phone,payload.notes,'Availability confirmation and payment required; extras quoted separately.'];const draft=lines.join('\n');document.getElementById('room-draft').value=draft;document.getElementById('room-mail').href='mailto:Admin@bonitamultiservices.com?subject='+encodeURIComponent('Meeting room request — '+payload.date)+'&body='+encodeURIComponent(draft);document.getElementById('room-result').hidden=false;}
 finally{sending=false;update();}
});
const todayEastern=new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());date.min=todayEastern;update();checkAvailability();
