"use strict";
(() => {
 const holidayDates=new Set(["2026-12-23","2026-12-24","2026-12-25","2026-12-30","2026-12-31","2027-01-01"]);
 const holidayNotice="Holiday office notice: BMS and QNP offices reopen Monday, January 4, 2027, by appointment. BMS service coordination requests can be submitted online 24/7; service availability is confirmed separately.";
 const holidayAck="Thank you for contacting us. Our office is currently closed for the holidays. You are welcome to submit your inquiry or request an appointment for our next available business day. We look forward to assisting you and wish you a wonderful holiday season!";
 const holidayToday=()=>{const p=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());const part=t=>p.find(x=>x.type===t).value;return part('year')+'-'+part('month')+'-'+part('day');};
 const isHolidayNoticePeriod=()=>holidayToday()>='2026-12-23'&&holidayToday()<='2027-01-03';

 if(isHolidayNoticePeriod()){const notice=document.createElement('aside');notice.setAttribute('role','note');notice.style.cssText='background:#fff5d8;color:#172943;border:1px solid #e2c775;padding:0.9rem 1.1rem;line-height:1.5;text-align:center;margin:0;';notice.textContent=holidayNotice;const header=document.querySelector('header');if(header)header.after(notice);else document.body.prepend(notice);}

 const catalog=[{"id": "notary-office", "label": "In-office notary", "family": "notary"}, {"id": "notary-mobile", "label": "Mobile notary", "family": "notary"}, {"id": "notary-online", "label": "Remote online notarization", "family": "notary"}, {"id": "notary-signing", "label": "Document signing services", "family": "notary"}, {"id": "notary-estate", "label": "Attorney-prepared document signing", "family": "notary"}, {"id": "notary-witness", "label": "Witness coordination", "family": "notary"}, {"id": "notary-i9", "label": "Employer-authorized I-9 support", "family": "notary"}, {"id": "apostille", "label": "Apostille services", "family": "notary"}, {"id": "tax-preparation", "label": "Tax preparation inquiry", "family": "tax"}, {"id": "tax-personal", "label": "Personal income tax preparation", "family": "tax"}, {"id": "tax-business", "label": "Business income tax preparation", "family": "tax"}, {"id": "preferred-network", "label": "Request a preferred vendor", "family": "network"}, {"id": "preferred-network-business", "label": "Business and facility service coordination", "family": "network"}, {"id": "vendor-application", "label": "Apply to the Preferred Vendor Network", "family": "vendor"}, {"id": "business-setup", "label": "Business setup and launch", "family": "consulting"}, {"id": "business-consulting", "label": "Business consulting and expansion", "family": "consulting"}, {"id": "sales-consulting", "label": "Sales strategy, implementation and training", "family": "consulting"}, {"id": "wedding-office", "label": "In-office wedding ceremony", "family": "wedding"}, {"id": "wedding-mobile", "label": "Mobile and destination wedding ceremony", "family": "wedding"}, {"id": "wedding-vows", "label": "Vow renewal or personalized ceremony", "family": "wedding"}, {"id": "marriage-registration", "label": "Marriage-license application assistance", "family": "wedding"}, {"id": "marriage-record", "label": "Certified marriage-record coordination", "family": "wedding"}, {"id": "premarital-guidance", "label": "Premarital course provider guidance", "family": "wedding"}, {"id": "wedding-provider", "label": "Apply as a wedding provider", "family": "wedding-vendor"}, {"id": "meeting-room", "label": "Office & creative space rental", "family": "room"}, {"id": "travel-cruise", "label": "Cruises \u2014 Book Your Getaway with Jenny", "family": "travel"}, {"id": "travel-vacation", "label": "Vacations \u2014 Book Your Getaway with Jenny", "family": "travel"}, {"id": "travel-honeymoon", "label": "Honeymoons \u2014 Book Your Getaway with Jenny", "family": "travel"}, {"id": "commercial-lodging", "label": "Commercial lodging services", "family": "lodging"}, {"id": "other", "label": "Help choosing a BMS service", "family": "other"}, {"id": "translation", "label": "Certified document translation inquiry", "family": "translation"}, {"id": "translation-sworn", "label": "Country-specific sworn translation inquiry", "family": "translation"}, {"id":"document-preparation","label":"Non-lawyer document preparation inquiry","family":"other"}];
 const travelURL='https://bookyourgetawaywithjenny.cruisebrothers.com/cb/';
 const byId=new Map(catalog.map(item=>[item.id,item]));
 const networkRoutes=new Map([['preferred-network','https://bms-qnp-operations-portal-1tx6.onrender.com/bms/request'],['preferred-network-business','https://bms-qnp-operations-portal-1tx6.onrender.com/bms/request'],['vendor-application','https://bms-qnp-operations-portal-1tx6.onrender.com/bms/enroll']]);
 function redirectNetwork(id,replace=false){const url=networkRoutes.get(id);if(!url)return false;if(replace)location.replace(url);else location.assign(url);return true;}
 const booking=document.getElementById('bms-booking-form');
 const storageKey='bms_service_handoff_v1';
 function stash(form,service){try{const d=new FormData(form);sessionStorage.setItem(storageKey,JSON.stringify({service,time:Date.now(),name:d.get('name')||d.get('Name')||'',email:d.get('email')||d.get('Email')||'',phone:d.get('phone')||d.get('Phone')||'',description:form.querySelector('[data-service-description]')?.value||''}));}catch{}}
 function switchService(form,id){if(redirectNetwork(id))return;if(byId.get(id)?.family==='travel'){location.assign(travelURL);return;}stash(form,id);location.assign('book.html?service='+encodeURIComponent(id));}
 const notaryDetail={'notary-office':'Office notary','notary-mobile':'Mobile notary','notary-online':'Remote online notarization','notary-signing':'Loan and title signing','notary-estate':'Attorney-prepared document signing','notary-witness':'Witness coordination','notary-i9':'Employer-authorized I-9 support','apostille':'Apostille facilitation'};
 for(const form of document.querySelectorAll('form[data-service-family]')){
  const select=form.querySelector('[data-all-services]'),description=form.querySelector('[data-service-description]');
  if(!select||!description)continue;
  select.addEventListener('change',()=>{const item=byId.get(select.value);if(!item)return;if(item.family!==form.dataset.serviceFamily){switchService(form,item.id);return;}if(form.id==='notary-inquiry'&&notaryDetail[item.id]){form.elements.service.value=notaryDetail[item.id];form.elements.service.dispatchEvent(new Event('change'));}});
  // Native forms include the selection; custom JSON handlers already send their existing description field.
  form.addEventListener('submit',event=>{const item=byId.get(select.value);if(!item||!description.value.trim()){event.preventDefault();event.stopImmediatePropagation();description.setCustomValidity(description.value.trim()?'':'Please briefly describe the service you need.');form.reportValidity();return;}if(item.family!==form.dataset.serviceFamily){event.preventDefault();event.stopImmediatePropagation();switchService(form,item.id);return;}const prefix='Requested service: '+item.label+'\n';if(!description.value.startsWith(prefix))description.value=prefix+description.value;},true);
  description.addEventListener('input',()=>description.setCustomValidity(''));
 }
 if(!booking)return;
 const preferredDate=booking.elements.preferred_date;
 function checkHolidayDate(){if(preferredDate)preferredDate.setCustomValidity(holidayDates.has(preferredDate.value)?'Our office is closed on this date. Choose another date, or leave this blank to request future service.':'');}
 if(preferredDate){preferredDate.addEventListener('input',checkHolidayDate);preferredDate.addEventListener('change',checkHolidayDate);}

 const service=booking.elements.requested_service,description=booking.elements.service_description;
 const query=new URLSearchParams(location.search);if(byId.has(query.get('service')))service.value=query.get('service');
 if(redirectNetwork(service.value,true))return;
 const taxMode=document.createElement('label');
 taxMode.hidden=true;
 taxMode.innerHTML='Tax appointment format *<select name="tax_appointment_format"><option value="">Choose in-office or virtual</option><option>In-office — Bonita Springs</option><option>Virtual appointment</option></select>';
 const taxHelp=document.createElement('p');
 taxHelp.className='bms-form-note';taxHelp.hidden=true;
 taxHelp.textContent='Tax preparation: in-office by appointment Monday–Friday, 10 AM–4 PM Eastern; virtual appointments by confirmation. Include only your return type and tax year below. Do not enter income amounts, Social Security numbers, taxpayer IDs, bank information or tax-document contents. Your preparer will confirm document-exchange instructions separately.';
 description.closest('label').before(taxMode,taxHelp);
 function updateTaxFields(){const isTax=byId.get(service.value)?.family==='tax';taxMode.hidden=taxHelp.hidden=!isTax;taxMode.querySelector('select').required=isTax;taxMode.querySelector('select').disabled=!isTax;if(service.value==='document-preparation')description.placeholder='Document type and requested clerical typing or organization only. Do not send confidential information, legal document contents or IDs. BMS does not give legal advice.';else if(isTax)description.placeholder='Example: Personal return for tax year 2026; virtual appointment preferred. No sensitive financial details.';else if(byId.get(service.value)?.family==='translation')description.placeholder='Document type, source/target languages, destination country, receiving institution and deadline only. Do not include document contents or ID numbers; wait for secure-transfer instructions.';else description.placeholder='What do you need help with? Include your goal, preferred timing and any useful non-sensitive details.';}
 service.addEventListener('change',()=>{if(redirectNetwork(service.value))return;if(byId.get(service.value)?.family==='travel'){location.assign(travelURL);return;}if(service.value==='meeting-room'){location.assign('meeting-room.html#reserve');return;}updateTaxFields();});
 if(service.value==='meeting-room'){location.replace('meeting-room.html#reserve');return;}
 try{const stored=JSON.parse(sessionStorage.getItem(storageKey)||'null');sessionStorage.removeItem(storageKey);if(stored&&Date.now()-stored.time<30*60*1000&&(!service.value||service.value===stored.service)){if(byId.has(stored.service))service.value=stored.service;for(const key of ['name','email','phone'])if(stored[key])booking.elements[key].value=stored[key];description.value=stored.description||'';}}catch{}
 if(redirectNetwork(service.value,true))return;
 if(byId.get(service.value)?.family==='travel'){location.replace(travelURL);return;}
 updateTaxFields();
 let sent=false,sending=false;
 description.addEventListener('input',()=>description.setCustomValidity(''));
 booking.addEventListener('submit',async event=>{
  event.preventDefault();if(sent||sending||redirectNetwork(service.value))return;checkHolidayDate();
  description.setCustomValidity(description.value.trim()?'':'Please briefly describe the service you need.');if(!booking.reportValidity())return;
  const item=byId.get(service.value);if(!item)return;
  const data=Object.fromEntries(new FormData(booking)),status=document.getElementById('bms-booking-status'),button=booking.querySelector('button[type=submit]'),fallback=document.getElementById('bms-booking-fallback');
  const summary=['Appointment request','Service: '+item.label,...(item.family==='tax'?['Tax appointment format: '+data.tax_appointment_format]:[]),'Preferred reply: '+data.contact_method,'Preferred date: '+(data.preferred_date||'Choose during scheduling'),'Brief: '+description.value.trim()].join('\n');
  const payload={name:data.name,email:data.email,phone:data.phone,company:'',location:data.location||'To confirm',service:'BMS appointment: '+item.label,summary,budget:'Confirm scope and itemized fees before payment',consent:booking.elements.consent.checked,website:data._honey||''};
  sending=true;button.disabled=true;status.textContent='Sending your service details to BMS…';fallback.hidden=true;
  try{
   const response=await fetch('https://bms-provider-payments.onrender.com/api/notary/inquiries',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:AbortSignal.timeout(25000)});
   const result=await response.json();if(!response.ok||!result.id)throw Error('Receipt could not be confirmed.');
   sent=true;status.textContent=holidayDates.has(holidayToday())?'Your request has been received. '+holidayAck:'Your request has been received. Continue below to complete scheduling.';button.textContent='Service details received';
   const box=document.getElementById('bms-booking-next'),link=document.getElementById('bms-schedule-link');
   const notaryKind={'notary-office':'office','notary-mobile':'mobile','notary-online':'online','apostille':'apostille'};
   if(notaryKind[item.id]){link.href='https://bms-provider-payments.onrender.com/notary-book?kind='+notaryKind[item.id];link.textContent=item.id==='apostille'?'Choose your apostille service':'Choose your notary appointment ';}
   else if(item.id==='document-preparation'){link.href='contact.html';link.textContent='Contact us to coordinate your office appointment';}
   else if(item.family==='wedding'){link.href='wedding-services.html#inquire';link.textContent='Complete your ceremony details';}
   else if(item.id==='wedding-provider'){link.href='wedding-providers.html#apply';link.textContent='Complete wedding provider application';}
   else if(item.family==='tax'){link.href='https://calendar.app.google/nbDSKFHGidPsuRhU6';link.textContent='Choose your tax appointment time ';}
   else{link.href='https://calendar.app.google/6BNgcTPhgPHVEg3n8';link.textContent='Choose your consultation time ';}
   document.getElementById('bms-booking-reference').textContent='Service: '+item.label+'. Request reference: '+result.id+'.';
   box.hidden=false;box.focus();box.scrollIntoView({behavior:'auto',block:'center'});
   if(typeof gtag==='function')gtag('event','generate_lead',{service:'bms_appointment',service_category:item.id});
  }catch{
   status.textContent='We could not confirm receipt, so scheduling has not opened. If an acknowledgment email arrives, contact BMS with that reference. Otherwise, try again or use the email request below.';
   const link=fallback.querySelector('a');link.href='mailto:Admin@bonitamultiservices.com?subject='+encodeURIComponent('BMS appointment — '+item.label)+'&body='+encodeURIComponent(['Name: '+data.name,'Email: '+data.email,'Phone: '+data.phone,'Location: '+payload.location,summary].join('\n'));fallback.hidden=false;button.disabled=false;
  }finally{sending=false;}
 });
})();
