import { $, esc, money, date, interval, api, session, action, badge, statuses, empty, pageTitle, submit, field, area,
  option, formData, errorBox, bindForm, button, newId, confirmForm, closeModal, notice } from './core.js';
import { orderContent, deliveryEditor } from './orders.js';

const captions={orders:'Заказы',attention:'Требуют внимания',products:'Товары',inventory:'Остатки',categories:'Категории',skus:'Компоненты',zones:'Зоны',slots:'Интервалы',holidays:'Праздничные даты',reviews:'Отзывы',notifications:'Уведомления',errors:'Ошибки интеграций',staff:'Сотрудники',settings:'Настройки',audit:'Аудит'};
const admins=Object.keys(captions);
const reload=()=>window.dispatchEvent(new HashChangeEvent('hashchange'));
const select=(key,label,values,current)=>`<label>${esc(label)}<select name="${key}" required>${values.map(([id,name])=>option(id,name,String(id)===String(current))).join('')}</select></label>`;
const check=(key,label,value=true)=>`<label class="check"><input type="checkbox" name="${key}" ${value?'checked':''}> ${esc(label)}</label>`;
const num=(key,label,value,min=0)=>field(key,label,value,`type="number" required min="${min}"`);
const price=(key,label,value=0)=>field(key,label,value/100,'type="number" required min="0" step="0.01"');
const parts=value=>String(value || '').split(/[,\n]+/).map(x=>x.trim()).filter(Boolean);
const lines=value=>String(value || '').split('\n').map(x=>x.trim()).filter(Boolean);
const dtime=(key,label,entry,required=false)=>field(key,`${label} (МСК)`,moscowInput(entry),`type="datetime-local" ${required?'required':''}`);
const isoMoscow=value=>value?`${value}+03:00`:null;
function moscowInput(value){
  if(!value) return '';
  const local=new Date(new Date(value).getTime()+3*3600000);
  return local.toISOString().slice(0,16);
}
const selectNames=rows=>rows.map(row=>[row.id,row.name]);
const noteField=()=>area('reason','Причина','','required minlength="3" maxlength="600"');
const measure=value=>Math.round(Number(value)*100);
const roles={admin:'Администратор',florist:'Флорист',courier:'Курьер'};
let dataCache=[];
const orderStates=['created','awaiting_payment','paid','confirmed','assembling','ready','in_delivery','delivered','cancelled'];
const adminApi='/api/admin/';
const orderLink=(id,context='orders')=>`<a class="button outline" href="#staff/${context}/${esc(id)}">Открыть</a>`;
const row=(title,desc,buttons='')=>`<div class="staff-row"><div><strong>${esc(title)}</strong>${desc?`<p>${esc(desc)}</p>`:''}</div><div class="row">${buttons}</div></div>`;
const table=(headers,rows)=>`<div class="scroll-table"><table><thead><tr>${headers.map(x=>`<th scope="col">${esc(x)}</th>`).join('')}</tr></thead><tbody>${rows.map(r=>`<tr>${r.map(x=>`<td>${esc(x ?? '—')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
const setup={
  categories:{path:'categories',title:'Категория',describe:x=>x.active?'Активна':'Скрыта',fields:x=>field('name','Название',x.name,'required minlength="2"')+check('active','Активна',x.active),parse:d=>({...d,active:Boolean(d.active)})},
  products:{path:'products',title:'Товар',describe:x=>`${money(x.price)} · ${x.active?'Опубликован':'Скрыт'}`,fields:productFields,parse:productPayload},
  skus:{path:'skus',title:'Компонент',describe:x=>`${x.code} · ${money(x.unit_price)} за шт.`,fields:x=>field('code','Код SKU',x.code,'required pattern="[A-Za-z0-9_\\-]{2,40}"')+field('name','Название',x.name,'required minlength="2"')+select('kind','Тип',[['stem','Цветок'],['material','Материал'],['accessory','Дополнение']],x.kind)+field('color','Цвет',x.color)+price('unit_price','Цена, ₽',x.unit_price)+check('custom_allowed','Доступен в конструкторе',x.custom_allowed??false)+check('active','Активен',x.active),parse:d=>({...d,unit_price:measure(d.unit_price),active:Boolean(d.active),custom_allowed:Boolean(d.custom_allowed)})},
  zones:{path:'delivery/zones',title:'Зона доставки',describe:x=>`${money(x.tariff)} · ${x.postal_prefixes.join(', ')}`,fields:x=>field('name','Название зоны',x.name,'required minlength="2"')+field('postal_prefixes','Префиксы индексов через запятую',x.postal_prefixes?.join(', '),'required')+price('tariff','Тариф, ₽',x.tariff)+check('active','Активна',x.active),parse:d=>({...d,postal_prefixes:parts(d.postal_prefixes),tariff:measure(d.tariff),active:Boolean(d.active)})},
  slots:{path:'delivery/slots',title:'Интервал',name:x=>interval(x),describe:x=>`Мест ${x.capacity} · занято ${x.booked} · надбавка ${money(x.surcharge)}`,fields:async x=>select('zone_id','Зона',selectNames(await api(adminApi+'delivery/zones')),x.zone_id)+dtime('starts_at','Начало',x.starts_at,true)+dtime('ends_at','Окончание',x.ends_at,true)+num('capacity','Вместимость',x.capacity||6,1)+price('surcharge','Надбавка, ₽',x.surcharge)+check('active','Активен',x.active),parse:d=>({...d,zone_id:Number(d.zone_id),capacity:Number(d.capacity),starts_at:isoMoscow(d.starts_at),ends_at:isoMoscow(d.ends_at),surcharge:measure(d.surcharge),active:Boolean(d.active)})},
  staff:{path:'staff',title:'Сотрудник',describe:x=>`${roles[x.role]} · ${x.email}`,addOnly:true,fields:()=>field('name','Имя','','required minlength="2"')+field('email','Email','','type="email" required')+field('password','Пароль','','type="password" required minlength="10"')+select('role','Роль',Object.entries(roles)),parse:d=>d},
};
async function productFields(x){
  const [categories,skuData]=await Promise.all([api(adminApi+'categories'),api(adminApi+'skus')]);
  const components=new Map((x.components||[]).map(item=>[item.sku_id,item]));
  return field('name','Название',x.name,'required minlength="2"')+select('category_id','Категория',selectNames(categories),x.category_id)
    +area('description','Описание',x.description,'required minlength="3" maxlength="4000"')+price('price','Цена, ₽',x.price)
    +area('photos','Ссылки на фото, по одной на строку',x.photos?.join('\n'),'required')
    +['keywords','occasions','colors'].map((key,i)=>field(key,['Ключевые слова','Поводы','Цвета'][i],x[key]?.join(', '))).join('')
    +area('attributes','Характеристики, по одной строке в формате Название=Значение',Object.entries(x.attributes||{}).map(([a,b])=>`${a}=${b}`).join('\n'))
    +'<h3>Состав товара</h3>'+skuData.skus.map(sku=>{const line=components.get(sku.id);return `<div class="columns">${num(`sku-${sku.id}`,sku.name,line?.quantity||0)}${check(`replace-${sku.id}`,'Разрешить замену',line?.allow_substitution||false)}</div>`;}).join('')+check('active','Опубликовать',x.active);
}
function productPayload(values){
  const components=Object.entries(values).filter(([key,val])=>key.startsWith('sku-')&&Number(val)>0).map(([key,val])=>({sku_id:Number(key.slice(4)),quantity:Number(val),allow_substitution:Boolean(values[`replace-${key.slice(4)}`])}));
  const attributes=Object.fromEntries(lines(values.attributes).filter(line=>line.includes('=')).map(line=>[line.split('=')[0].trim(),line.slice(line.indexOf('=')+1).trim()]));
  return {category_id:Number(values.category_id),name:values.name,description:values.description,price:measure(values.price),photos:lines(values.photos),keywords:parts(values.keywords),occasions:parts(values.occasions),colors:parts(values.colors),attributes,active:Boolean(values.active),components};
}
export async function showStaff(target,section,detail) {
  const role=session.user?.role;
  if(!role||role==='customer') {target.innerHTML=pageTitle('Рабочий кабинет')+empty('Войдите под аккаунтом сотрудника.')+button('Войти','account');return;}
  if(role==='florist') {await floristPage(target,detail);return;}
  if(role==='courier') {await courierPage(target);return;}
  section=admins.includes(section)?section:'orders';
  target.innerHTML=`${pageTitle('Рабочий кабинет','Управление интернет-магазином')}<nav class="tabs staff-tabs" aria-label="Разделы сотрудника">${admins.map(key=>`<a class="tab ${key===section?'selected':''}" href="#staff/${key}">${captions[key]}</a>`).join('')}</nav><section id="staff-content" class="panel stack" aria-labelledby="staff-title"><h2 id="staff-title" class="subheading">${captions[section]}</h2></section>`;
  const content=$('#staff-content',target);
  if(section==='orders'||section==='attention') {if(detail) await adminOrder(content,detail);else await adminOrders(content,section);}
  else if(setup[section]) await manageRows(content,section);
  else if(section==='inventory') await inventory(content);
  else if(section==='holidays') await holidays(content);
  else if(section==='settings') await settingsPage(content);
  else await logPage(content,section);
}
async function adminOrders(root,key){
  const path=key==='attention'?'operations/attention':'orders';
  if(key==='orders') root.insertAdjacentHTML('beforeend',`<form class="row" id="staff-order-filter"><label>Статус<select name="status">${option('','Все статусы')}${orderStates.map(s=>option(s,statuses[s])).join('')}</select></label><label>Оплата<select name="payment_status">${option('','Любая')}${['unpaid','pending','succeeded','failed','expired','refund_required','refunded'].map(s=>option(s,statuses[s]||'Платёж не создан')).join('')}</select></label>${field('slot_id','ID интервала','','type="number" min="1"')}${field('created_from','Дата от','','type="date"')}${field('created_to','Дата до','','type="date"')}${check('archived','Архив',false)}${errorBox}${submit('Применить')}</form>`);
  root.insertAdjacentHTML('beforeend','<div class="staff-rows" id="staff-order-list"></div>');
  async function load(params=''){
    const orders=await api(`${adminApi}${path}${params}`);
    $('#staff-order-list',root).innerHTML=orders.length?orders.map(order=>row(order.delivery?.address||order.id,`${date(order.created_at)} · ${money(order.total)}`,badge(order.status)+orderLink(order.id,key))).join(''):empty('Заказы не найдены');
  }
  await load();
  if($('#staff-order-filter',root)) bindForm($('#staff-order-filter',root),async form=>{
    const values=formData(form);
    for (const key of ['created_from','created_to']) if(values[key]) values[key]+='T00:00:00+03:00';
    await load('?'+new URLSearchParams(Object.entries(values).filter(([,v])=>v).map(([k,v])=>[k,k==='archived'?'true':v])));
  });
}
async function adminOrder(root,id){
  const order=await api(`${adminApi}orders/${id}`);
  const command=(name,value)=>button(name,'admin-command',id,`data-command="${value}"`);
  const commands=[];
  if(order.status==='paid') commands.push(command('Подтвердить заказ','confirm'));
  if(order.status==='ready') commands.push(command('Передать курьеру','handoff'));
  if(['created','awaiting_payment','paid','confirmed','assembling'].includes(order.status)) commands.push(command('Изменить доставку','delivery'));
  if(['created','awaiting_payment','paid','confirmed','assembling','ready'].includes(order.status)) commands.push(command('Отменить заказ','cancel'));
  if (order.cancellation_requested&&['paid','confirmed'].includes(order.status)) commands.push(command('Отклонить запрос отмены','cancel-request/reject'));
  if (!order.archive&&['delivered','cancelled'].includes(order.status)) commands.push(command('Архивировать','archive'));
  if (session.demo&&order.payment?.external_id.startsWith('demo-pay-')&&['awaiting_payment','cancelled'].includes(order.status)) commands.push(button('Тестовый платёж','demo-pay',order.payment.external_id,`data-status="${esc(order.payment.status)}"`));
  root.insertAdjacentHTML('beforeend',`<a href="#staff/orders" class="text-link">← К списку заказов</a><div class="row">${commands.join('')}</div>${orderContent(order,{staff:true})}
    ${order.reservations.length?'<h3>Резервы и списания</h3>'+table(['SKU','Партия','Количество','Статус'],order.reservations.map(r=>[r.sku_id,r.lot,r.quantity,statuses[r.state]||r.state])):''}`);
}
action('admin-command',async node=>{
  const {id,command}=node.dataset;const url=`${adminApi}orders/${id}`;
  if(command==='delivery'){deliveryEditor(await api(url),`${url}/delivery`,reload);return;}
  if(command==='confirm'){await api(`${url}/confirm`,{method:'POST'});reload();notice('Заказ подтверждён');return;}
  if(command==='handoff'){
    const people=(await api(adminApi+'staff')).filter(person=>person.role==='courier');
    confirmForm('Передать в доставку',select('courier_id','Курьер',session.demo?selectNames(people):[['','Внешняя служба'],...selectNames(people)]),'Передать',async form=>{
      const val=formData(form).courier_id; await api(`${url}/handoff`,{method:'POST',body:{courier_id:val?Number(val):null}});finish('Заказ передан курьеру');
    });return;
  }
  const title={cancel:'Отмена заказа',archive:'Архивация','cancel-request/reject':'Отклонение запроса отмены'}[command];
  confirmForm(title,noteField(),'Подтвердить',async form=>{await api(`${url}/${command}`,{method:'POST',body:formData(form)});finish('Изменения сохранены');});
});
action('demo-pay',node=>{
  const status=node.dataset.status;
  const choices=status==='refund_required'?[['refunded','Возврат выполнен']]:[['succeeded','Оплата успешна'],['failed','Ошибка оплаты']];
  confirmForm('Тестовый платёж',select('status','Результат',choices),'Отправить событие',async form=>{
    await api(`/api/demo/payments/${node.dataset.id}/event`,{method:'POST',body:{...formData(form),event_id:newId()}});finish('Статус платежа обновлён');
  });
});
function finish(message){closeModal();reload();notice(message);}
async function floristPage(target,id){
  target.innerHTML=pageTitle('Кабинет флориста','Очередь сборки по времени готовности');
  if(!id){const orders=await api('/api/florist/orders');target.innerHTML+=`<div class="panel stack">${orders.length?orders.map(order=>row(`Готовность к ${date(order.ready_by)}`,order.wishes,badge(order.status)+orderLink(order.id,'assembly'))).join(''):empty('В очереди пока нет заказов')}</div>`;return;}
  const order=await api(`/api/florist/orders/${id}`);
  const command=(label,value)=>button(label,'florist-command',id,`data-command="${value}"`);
  target.innerHTML+=`<div class="stack"><a href="#staff" class="text-link">← К очереди сборки</a><div class="row">${order.status==='confirmed'?command('Начать сборку','start'):''}${order.status==='assembling'?command('Завершить сборку','finish'):''}${['confirmed','assembling'].includes(order.status)&&order.checkout.substitution_policy!=='none'?command('Предложить замену','substitutions'):''}</div>${orderContent(order,{staff:true})}</div>`;
}
action('florist-command',async node=>{
  const {id,command}=node.dataset;const url=`/api/florist/orders/${id}`;
  if(command!=='substitutions'){await api(`${url}/${command}`,{method:'POST'});reload();notice(command==='finish'?'Сборка завершена':'Сборка начата');return;}
  const order=await api(url);
  const originals=order.items.flatMap(item=>item.original_recipe.filter(line=>order.replacement_options[line.sku_id]?.length).map(line=>[`${item.id}:${line.sku_id}`,`${item.name} · ${line.name}`]));
  if(!originals.length) throw new Error('В заказе нет компонентов с разрешёнными заменами');
  confirmForm('Предложить замену',select('original','Исходный компонент',originals)+select('replacement_id','Новый компонент',[])+num('quantity','Количество',1,1)+noteField(),'Отправить предложение',async form=>{
    const d=formData(form);const [item_id,original_id]=d.original.split(':').map(Number);
    await api(`${url}/substitutions`,{method:'POST',body:{item_id,original_id,replacement_id:Number(d.replacement_id),quantity:Number(d.quantity),reason:d.reason}});finish('Замена записана');
  });
  const form=$('#modal-body form');
  function updateOptions(){
    const sku=form.elements.original.value.split(':')[1];
    form.elements.replacement_id.innerHTML=order.replacement_options[sku].map(rule=>option(rule.replacement_id,rule.name)).join('');
  }
  form.elements.original.addEventListener('change',updateOptions);updateOptions();
});
async function courierPage(target){
  const orders=await api('/api/courier/tasks');
  target.innerHTML=pageTitle('Кабинет курьера','Назначенные вам доставки')+`<div class="stack">${orders.length?orders.map(order=>`<article class="panel stack"><div class="row space-between"><h3>${esc(order.address)}</h3>${badge(order.status)}</div><p>${interval(order)} · ${esc(order.postal_code)}</p><p>${esc(order.recipient_name)} · <a class="text-link" href="tel:${esc(order.contact_phone)}">${esc(order.contact_phone)}</a></p>${order.comment?`<p>${esc(order.comment)}</p>`:''}${order.status!=='delivered'?`<div class="row">${button('Доставлено','courier-event',order.order_id,'data-status="delivered"')}${button('Проблема доставки','courier-event',order.order_id,'data-status="failed"')}</div>`:''}</article>`).join(''):empty('Доставок пока нет')}</div>`;
}
action('courier-event',node=>confirmForm('Отметить результат доставки',area('comment','Комментарий','','maxlength="600"'),'Подтвердить',async form=>{
  await api(`/api/courier/tasks/${node.dataset.id}/events`,{method:'POST',body:{...formData(form),event_id:newId(),status:node.dataset.status,occurred_at:new Date().toISOString()}});finish('Статус доставки обновлён');
}));
async function manageRows(root,section){
  const cfg=setup[section];const result=await api(adminApi+cfg.path);dataCache=section==='skus'?result.skus:result;
  root.insertAdjacentHTML('beforeend',`<div class="row">${button('Добавить','staff-edit','',`data-section="${section}"`)}${section==='skus'?button('Правила замены','sku-rule'):''}</div><div class="staff-rows">${dataCache.length?dataCache.map(item=>row(cfg.name?.(item)||item.name,cfg.describe(item),cfg.addOnly?'':button('Редактировать','staff-edit',item.id,`data-section="${section}"`))).join(''):empty('Записей пока нет')}</div>`);
}
action('staff-edit',async node=>{
  const {section,id}=node.dataset; const config=setup[section]; const item=id?dataCache.find(row=>String(row.id)===id):{};
  confirmForm(config.title,await config.fields(item),'Сохранить',async form=>{
    await api(adminApi+config.path+(id?`/${id}`:''),{method:id?'PUT':'POST',body:config.parse(formData(form))});finish('Запись сохранена');
  });
});
action('sku-rule',async()=>{
  const data=await api(adminApi+'skus');const options=selectNames(data.skus);
  const current=data.substitutions.map(rule=>{ const original=data.skus.find(s=>s.id===rule.original_id);const next=data.skus.find(s=>s.id===rule.replacement_id);return row(`${original?.name} → ${next?.name}`,rule.equivalent?'Эквивалентная':'По согласованию',button('Убрать','remove-rule',rule.original_id,`data-alt="${rule.replacement_id}"`)); }).join('');
  confirmForm('Правила замены',current+select('original','Исходный SKU',options)+select('replacement','Заменитель',options)+check('equivalent','Эквивалентная замена',false),'Сохранить правило',async form=>{
    const data=formData(form);await api(`${adminApi}skus/${data.original}/substitutes/${data.replacement}`,{method:'PUT',body:{equivalent:Boolean(data.equivalent)}});finish('Правило сохранено');
  });
});
action('remove-rule',async node=>{await api(`${adminApi}skus/${node.dataset.id}/substitutes/${node.dataset.alt}`,{method:'DELETE'});finish('Правило удалено');});
async function inventory(root){
  const data=await api(adminApi+'inventory');dataCache=data.batches;
  root.insertAdjacentHTML('beforeend',`<div class="row">${button('Принять партию','batch-edit')}</div>${table(['Компонент','Фактический','Резерв','Доступно'],data.skus.map(x=>[x.name,x.quantity,x.reserved,x.available]))}<h3>Партии</h3>${data.batches.map(x=>row(`${x.sku_name} · ${x.lot}`,`${x.quantity} шт. · срок годности ${date(x.expires_at)}`,button('Корректировка','batch-edit',x.id))).join('')}`);
}
action('batch-edit',async node=>{
  const id=node.dataset.id;const item=dataCache.find(x=>String(x.id)===id);
  const markup=id?num('quantity','Фактический остаток',item.quantity)+noteField():select('sku_id','Компонент',selectNames((await api(adminApi+'skus')).skus))+field('lot','Название партии','','required minlength="2"')+num('quantity','Количество',0)+dtime('expires_at','Срок годности','')+noteField();
  confirmForm(id?'Корректировка партии':'Приём партии',markup,'Сохранить',async form=>{
    const d=formData(form);d.quantity=Number(d.quantity);
    if(!id){d.sku_id=Number(d.sku_id);d.expires_at=isoMoscow(d.expires_at);}
    await api(adminApi+'inventory/batches'+(id?`/${id}`:''),{method:id?'PATCH':'POST',body:d});finish('Партия сохранена');
  });
});
async function holidays(root){
  dataCache=await api(adminApi+'delivery/holidays');
  root.insertAdjacentHTML('beforeend',`<div class="row">${button('Добавить дату','holiday-edit')}</div>${dataCache.map(x=>row(x.day,`Лимит мест: ${x.capacity_limit??'без ограничения'}`,button('Редактировать','holiday-edit',x.day)+button('Снять ограничения','holiday-remove',x.day))).join('')}`);
}
action('holiday-edit',node=>{
  const id=node.dataset.id;const item=dataCache.find(x=>x.day===id)||{};
  confirmForm('Праздничная дата',field('day','Дата',item.day,'type="date" required')+field('disabled_products','ID недоступных товаров через запятую',item.disabled_products?.join(', '))+field('capacity_limit','Лимит мест',item.capacity_limit,'type="number" min="0"')+dtime('cutoff_at','Конец приёма заказов',item.cutoff_at)+[['none','Запрет замены'],['approval','Согласование'],['equivalent','Эквивалентная замена']].map(([key,name])=>check(key,name,item.substitution_policies?.includes(key)??true)).join(''),'Сохранить',async form=>{
    const d=formData(form);await api(`${adminApi}delivery/holidays/${d.day}`,{method:'PUT',body:{disabled_products:parts(d.disabled_products).map(Number),capacity_limit:d.capacity_limit===''?null:Number(d.capacity_limit),cutoff_at:isoMoscow(d.cutoff_at),substitution_policies:['none','approval','equivalent'].filter(key=>d[key])}});finish('Дата сохранена');
  });
});
action('holiday-remove',node=>confirmForm('Снять ограничения',`<p>Удалить ограничения на ${esc(node.dataset.id)}?</p>`,'Подтвердить',async()=>{await api(`${adminApi}delivery/holidays/${node.dataset.id}`,{method:'DELETE'});finish('Ограничения сняты');}));
async function settingsPage(root){
  const data=await api(adminApi+'settings');const settings={reserve_minutes:'Резерв, минут',preorder_days:'Предзаказ, дней',assembly_minutes:'Сборка, минут',custom_min_stems:'Минимум стеблей',custom_max_stems:'Максимум стеблей'};
  root.insertAdjacentHTML('beforeend',`<form class="form-stack">${Object.entries(settings).map(([key,name])=>num(key,name,data[key],key==='assembly_minutes'?0:1)).join('')}${price('custom_fee','Работа флориста, ₽',data.custom_fee)}${errorBox}${submit('Сохранить настройки')}</form>`);
  bindForm($('form',root),async form=>{const d=formData(form);const body=Object.fromEntries(Object.keys(settings).map(key=>[key,Number(d[key])]));body.custom_fee=measure(d.custom_fee);await api(adminApi+'settings',{method:'PUT',body});notice('Настройки сохранены');});
}
async function logPage(root,section){
  const rows=await api(adminApi+(section==='errors'?'integration-errors':section));
  let content;
  if(section==='reviews') content=rows.map(x=>row(`${x.rating} из 5 · ${x.text}`,x.visible?'Опубликован':'Скрыт',button(x.visible?'Скрыть':'Опубликовать','review-visibility',x.id,`data-visible="${!x.visible}"`))).join('');
  else if(section==='notifications') content=rows.map(x=>row(`${x.event} · ${statuses[x.status]||x.status}`,`${x.recipient} · попыток: ${x.attempts}`,x.status==='failed'?button('Повторить','retry-notification',x.id):'')).join('');
  else if(section==='errors') content=table(['Служба','Операция','Ошибка','Заказ','Дата'],rows.map(x=>[x.service,x.operation,x.error_type,x.order_id,date(x.created_at)]));
  else content=table(['Действие','Исполнитель','Объект','Дата'],rows.map(x=>[x.action,x.actor,x.entity_id,date(x.created_at)]));
  root.insertAdjacentHTML('beforeend',rows.length?content:empty('Записей пока нет'));
}
action('review-visibility',async node=>{await api(`${adminApi}reviews/${node.dataset.id}`,{method:'PATCH',body:{visible:node.dataset.visible==='true'}});finish('Видимость отзыва обновлена');});
action('retry-notification',async node=>{await api(`${adminApi}notifications/${node.dataset.id}/retry`,{method:'POST'});finish('Уведомление поставлено в очередь');});
