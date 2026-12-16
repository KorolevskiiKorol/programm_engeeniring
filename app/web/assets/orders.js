import { $, esc, money, date, interval, api, session, action, badge, statuses, empty, pageTitle, submit, field, area,
  option, formData, errorBox, bindForm, button, cartData, updateCount, newId, confirmForm, closeModal, dialog, notice,
  safeUrl, apiError } from './core.js';

const policyNames = {none:'Запретить замены',approval:'Только после согласования',equivalent:'Разрешить эквивалентные замены'};
const phoneAttrs = 'type="tel" required pattern="[+][1-9][0-9]{9,14}" placeholder="+79990001122"';
const postAttrs = 'required inputmode="numeric" pattern="[0-9]{6}" maxlength="6" placeholder="190000"';
const slotOptions = data => data.slots.map(slot=>option(slot.id,`${interval(slot)} · ${money(slot.delivery_fee)}`)).join('');
const editable = ['created','awaiting_payment','paid','confirmed'];
const eligible = () => !session.user || session.user.role === 'customer';

export async function showCheckout(target) {
  const cart = await cartData();
  if (!eligible() || !cart.items.length) { target.innerHTML=pageTitle('Оформление заказа')+empty('Добавьте товары в корзину, чтобы оформить заказ.'); return; }
  target.innerHTML = `${pageTitle('Оформление заказа')}<form class="two-col" id="checkout-form">
    <div class="panel form-stack"><h3>Покупатель</h3><div class="columns">${field('buyer_name','Имя',session.user?.name,'required minlength="2" maxlength="160" autocomplete="name"')}${field('buyer_phone','Телефон','',phoneAttrs)}${field('buyer_email','Email для уведомлений',session.user?.email,'type="email" required autocomplete="email"')}</div>
    <h3>Получатель</h3><label class="check"><input type="checkbox" name="same_recipient"> Я получатель</label><div class="columns">${field('recipient_name','Имя получателя','','required minlength="2" maxlength="160"')}${field('recipient_phone','Телефон получателя','',phoneAttrs)}</div>
    <h3>Доставка</h3><div class="columns">${field('postal_code','Почтовый индекс','',postAttrs)}${field('day','Желаемая дата','','type="date"')}</div><label>Интервал<select name="slot_id" required><option value="">Сначала укажите индекс</option></select></label><p class="field-note" data-slot-message aria-live="polite"></p>
    ${field('address','Улица, дом, квартира','','required minlength="5" maxlength="350" autocomplete="street-address"')}
    ${area('courier_comment','Комментарий для курьера','','maxlength="600"')}
    <h3>Пожелания и замены</h3><label>Правило замены<select name="substitution_policy" required>${Object.entries(policyNames).map(([v,n])=>option(v,n,v==='approval')).join('')}</select></label>
    ${area('card_text','Текст открытки','','maxlength="600"')}${area('wishes','Пожелания флористу','','maxlength="1000"')}
    <label class="check"><input type="checkbox" name="anonymous"> Анонимный подарок</label><label class="check"><input type="checkbox" name="contact_recipient" checked> Курьер связывается с получателем</label></div>
    <div class="panel stack"><h3>Ваш заказ</h3><ul class="order-items">${cart.items.map(item=>`<li class="money-row"><span>${esc(item.name)} × ${item.quantity}</span><strong>${money(item.line_total)}</strong></li>`).join('')}</ul><div class="money-row"><span>Доставка</span><strong id="shipping">—</strong></div><div class="money-row summary-total"><span>Итого</span><strong id="checkout-total">${money(cart.subtotal)}</strong></div><p class="field-note" data-quote-message aria-live="polite"></p>${errorBox}${submit('Рассчитать и проверить')}</div></form>`;
  const form=$('form',target);
  const slotSelect=form.elements.slot_id;
  const slotMessage=$('[data-slot-message]',form);
  const quoteMessage=$('[data-quote-message]',form);
  const submitButton=$('button[type=submit]',form);
  let slotVersion=0, timer, quote=null, signature='', key='', slots=[];
  function updateShipping() {
    const slot=slots.find(item=>item.id===Number(slotSelect.value));
    $('#shipping',form).textContent=slot?money(slot.delivery_fee):'—';
    $('#checkout-total',form).textContent=money(cart.subtotal+(slot?.delivery_fee || 0));
  }
  function invalidateQuote() {
    quote=null; quoteMessage.textContent=''; submitButton.textContent='Рассчитать и проверить'; updateShipping();
  }
  function changeRecipient() {
    const same=form.elements.same_recipient.checked;
    for (const suffix of ['name','phone']) {
      const target=form.elements[`recipient_${suffix}`];
      target.disabled=same;
      if(same) target.value=form.elements[`buyer_${suffix}`].value;
    }
  }
  function queueSlots() {
    const current=++slotVersion; clearTimeout(timer);
    slots=[]; slotSelect.innerHTML=option('','Выберите интервал'); slotMessage.textContent='';
    if (!/^[0-9]{6}$/.test(form.elements.postal_code.value)) {slotMessage.textContent='Введите шестизначный индекс';return;}
    slotMessage.textContent='Проверяем интервалы…';
    timer=setTimeout(async()=>{
      const data=formData(form);
      try {
        const result=await api(`/api/delivery/availability?${new URLSearchParams({postal_code:data.postal_code,...(data.day?{day:data.day}:{})})}`,{publicRequest:true});
        if(current!==slotVersion) return;
        slots=result.slots; slotSelect.innerHTML=option('','Выберите интервал')+slotOptions(result);
        slotMessage.textContent=result.available ? result.zone.name : 'Нет свободных интервалов для этого адреса и даты';
      } catch(error) {if(current===slotVersion) slotMessage.textContent=apiError(error);}
    },200);
  }
  form.addEventListener('input',event=>{
    changeRecipient();
    if (['postal_code','day'].includes(event.target.name)) queueSlots();
    invalidateQuote();
  });
  bindForm(form,async()=>{
    const data=formData(form);
    const body={buyer:{name:data.buyer_name,phone:data.buyer_phone},buyer_email:data.buyer_email,
      recipient:data.same_recipient?{name:data.buyer_name,phone:data.buyer_phone}:{name:data.recipient_name,phone:data.recipient_phone},
      postal_code:data.postal_code,slot_id:Number(data.slot_id),address:data.address,substitution_policy:data.substitution_policy,
      courier_comment:data.courier_comment,card_text:data.card_text,wishes:data.wishes,anonymous:Boolean(data.anonymous),contact_recipient:Boolean(data.contact_recipient)};
    if (!quote || signature!==JSON.stringify(body)) {
      const candidate=await api('/api/checkout/quote',{method:'POST',body});
      if (!candidate.can_checkout) throw new Error('В выбранном интервале не хватает позиций. Проверьте корзину или выберите другое время.');
      quote=candidate; signature=JSON.stringify(body); key=newId();
      $('#shipping',form).textContent=money(quote.delivery_fee); $('#checkout-total',form).textContent=money(quote.total);
      quoteMessage.textContent=quote.planned_substitutions.length?'В расчёт включены разрешённые эквивалентные замены. Проверьте сумму и подтвердите заказ.':'Цены и наличие проверены. Подтвердите резервирование заказа.';
      submitButton.textContent='Подтвердить заказ'; return;
    }
    let order;
    try { order=await api('/api/checkout',{method:'POST',body:{...body,expected_total:quote.total},headers:{'Idempotency-Key':key}}); }
    catch (error) {if(error.status===409) invalidateQuote(); throw error;}
    updateCount({items:[]}); location.hash=`orders/${order.id}`; notice('Заказ оформлен. Товары и интервал зарезервированы.');
  });
}

export async function showOrders(target) {
  target.innerHTML=pageTitle('Мои заказы','Следите за оплатой, сборкой и доставкой');
  if (!eligible()) {target.innerHTML+=empty('Заказы покупателей доступны из рабочего кабинета.')+'<a class="button primary" href="#staff">Рабочий кабинет</a>';return;}
  if (!session.token && !session.guest) {target.innerHTML+=`${empty('Войдите или оформите заказ как гость.')}${button('Войти','account')}`;return;}
  const data=await api('/api/orders');
  target.innerHTML+=`<div class="stack">${data.length ? data.map(item=>`<a class="panel order-summary" href="#orders/${esc(item.id)}"><div><strong>Заказ от ${date(item.created_at)}</strong><p>${esc(item.delivery.address)}</p></div><div class="row">${badge(item.status)}<strong>${money(item.total)}</strong></div></a>`).join('') : empty('Здесь появятся ваши заказы.')}</div>`;
}
export function orderContent(order,{staff=false}={}) {
  const data=order.checkout || {};
  const delivery=order.delivery || {};
  return `<div class="two-col"><div class="panel stack"><div class="row space-between"><h3>Состав заказа</h3>${badge(order.status)}</div><p class="small-id">${esc(order.id)}</p>
  <ul class="order-items">${order.items.map(item=>`<li><div class="money-row"><strong>${esc(item.name)} × ${item.quantity}</strong><span>${money(item.quantity*item.unit_price)}</span></div><small>${(item.actual_recipe || []).map(x=>`${esc(x.name)} × ${x.quantity}`).join(', ')}</small></li>`).join('')}</ul>
  ${data.card_text?`<p><strong>Открытка</strong> ${esc(data.card_text)}</p>`:''}${data.wishes?`<p><strong>Пожелания</strong> ${esc(data.wishes)}</p>`:''}${order.cancellation_requested?`<p class="error">Запрошена отмена: ${esc(order.cancellation_requested)}</p>`:''}
  ${order.substitutions?.length ? `<h3>Замены</h3>${order.substitutions.map(s=>`<div class="staff-row"><div>${esc(s.original_name)} → ${esc(s.replacement_name)} × ${s.quantity}<p>${esc(s.reason)}</p></div>${badge(s.status)}${!staff&&s.status==='pending'?`<div class="row">${button('Принять','decision',s.id,`data-order="${esc(order.id)}" data-accept="true"`)}${button('Отклонить','decision',s.id,`data-order="${esc(order.id)}"`)}</div>`:''}</div>`).join('')}` : ''}</div>
  <div class="panel stack"><h3>Доставка и оплата</h3>${delivery.address?`<p>${esc(delivery.address)}<br>${interval(delivery)}</p>`:delivery.ready_by?`<p>Готовность к ${date(delivery.ready_by)}</p>`:''}
  ${data.recipient?`<p>${esc(data.recipient.name)} · ${esc(data.recipient.phone)}</p>`:''}
  ${staff&&data.buyer?`<p><strong>Покупатель</strong><br>${esc(data.buyer.name)} · ${esc(data.buyer.phone)}<br>${esc(data.buyer_email)}</p>`:''}
  <div class="money-row"><span>Доставка</span><strong>${money(order.delivery_fee)}</strong></div><div class="money-row summary-total"><span>Итого</span><strong>${money(order.total)}</strong></div>
  ${order.payment?`<div class="row"><span>Платёж</span>${badge(order.payment.status)}</div>`:''}
  ${['created','awaiting_payment'].includes(order.status)?`<p>Резерв до ${date(order.reserve_until)}</p>`:''}
  ${!staff&&['created','awaiting_payment'].includes(order.status)?`<button class="button primary" data-action="pay" data-id="${esc(order.id)}">${order.payment?'Открыть оплату':'Перейти к оплате'}</button>`:''}
  ${!staff&&editable.includes(order.status)?`<div class="row">${button('Изменить доставку','change-delivery',order.id)}${!order.cancellation_requested?button('Запросить отмену','request-cancel',order.id):''}</div>`:''}
  ${!staff&&order.status==='delivered'&&session.user?.role==='customer'?button('Оставить отзыв','review',order.id):''}</div></div>
  <div class="panel stack"><h3>История</h3>${order.history?.length?`<ul class="order-items">${order.history.map(event=>`<li class="money-row"><span>${esc(statuses[event.status] || ({'order.delivery_changed':'Доставка изменена','order.substitution':'Замена','delivery.event':'Событие доставки'})[event.action] || 'Обновление')}</span><span>${date(event.created_at)}</span></li>`).join('')}</ul>`:'<p>Событий пока нет.</p>'}</div>`;
}
export async function showOrder(target,id) {
  const order=await api(`/api/orders/${encodeURIComponent(id)}`);
  target.innerHTML=`${pageTitle('Заказ')}<div class="stack"><a class="text-link" href="#orders">← К моим заказам</a>${orderContent(order)}</div>`;
}
const reload = () => window.dispatchEvent(new HashChangeEvent('hashchange'));
export function deliveryEditor(order,path,onSaved) {
  confirmForm('Изменить доставку',`${field('postal_code','Почтовый индекс',order.delivery.postal_code,postAttrs)}${field('address','Адрес',order.delivery.address,'required minlength="5" maxlength="350"')}<label>Интервал<select name="slot_id" required>${option(order.delivery.slot_id,interval(order.delivery))}</select></label>${area('reason','Причина изменения','','required minlength="3" maxlength="600"')}`,'Сохранить',async form=>{
    const body=formData(form); body.slot_id=Number(body.slot_id); body.expected_version=order.version;
    await api(path,{method:'PATCH',body}); closeModal(); await onSaved(); notice('Доставка обновлена');
  });
  const form=$('#modal-body form');
  async function loadSlots() {
    const postcode=form.elements.postal_code.value;
    if(!/^\d{6}$/.test(postcode)) return;
    try {
      const data=await api(`/api/delivery/availability?postal_code=${postcode}`,{publicRequest:true});
      const original=postcode===order.delivery.postal_code&&!data.slots.some(row=>row.id===order.delivery.slot_id) ? option(order.delivery.slot_id,interval(order.delivery)) : '';
      form.elements.slot_id.innerHTML=original+slotOptions(data) || option('','Интервалов нет');
      if(original||data.slots.some(row=>row.id===order.delivery.slot_id)) form.elements.slot_id.value=order.delivery.slot_id;
    } catch(error){notice(apiError(error));}
  }
  form.elements.postal_code.addEventListener('change',loadSlots); void loadSlots();
}
action('pay',async node=>{
  const payment=await api(`/api/orders/${node.dataset.id}/payment`,{method:'POST'});
  const url=safeUrl(payment.payment_url);
  if (payment.payment_url.startsWith('/api/demo/')) {
    dialog('Учебная оплата',`<div class="stack"><p>Сумма к оплате <strong>${money(payment.amount)}</strong>. Подтвердить тестовый платёж можно в рабочем кабинете администратора.</p><p class="small-id">${esc(payment.external_id)}</p>${button('Обновить статус','refresh-order')}</div>`);
  } else if (url) { dialog('Оплата заказа',`<div class="stack"><p>К оплате ${money(payment.amount)}</p><a class="button primary" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Открыть платёжную страницу</a>${button('Обновить статус','refresh-order')}</div>`); }
  else throw new Error('Провайдер не вернул ссылку на оплату');
});
action('refresh-order',()=>{closeModal();reload();});
action('request-cancel',node=>confirmForm('Запросить отмену',area('reason','Причина','','required minlength="3" maxlength="600"'),'Отправить запрос',async form=>{
  await api(`/api/orders/${node.dataset.id}/cancel-request`,{method:'POST',body:formData(form)}); closeModal(); reload(); notice('Запрос обработан');
}));
action('change-delivery',async node=>{ const path=`/api/orders/${node.dataset.id}`; deliveryEditor(await api(path),`${path}/delivery`,reload); });
action('decision',async node=>{await api(`/api/orders/${node.dataset.order}/substitutions/${node.dataset.id}/decision`,{method:'POST',body:{accept:node.dataset.accept==='true'}});reload();notice('Решение сохранено');});
action('review',node=>confirmForm('Отзыв о заказе',`<label>Оценка<select name="rating">${[5,4,3,2,1].map(n=>option(n,`${n} из 5`)).join('')}</select></label>${area('text','Ваш отзыв','','required minlength="3" maxlength="3000"')}`,'Опубликовать',async form=>{
  const body=formData(form);body.rating=Number(body.rating);await api(`/api/orders/${node.dataset.id}/review`,{method:'POST',body});closeModal();notice('Отзыв опубликован');node.disabled=true;node.hidden=true;
}));
