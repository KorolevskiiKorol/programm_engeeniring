export const $ = (selector, root = document) => root.querySelector(selector);
export const all = (selector, root = document) => [...root.querySelectorAll(selector)];
export const esc = (value = '') => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[char]);
export const icon = name => `<i class="symbol" aria-hidden="true">${name}</i>`;
export const money = value => new Intl.NumberFormat('ru-RU', {style:'currency',currency:'RUB',maximumFractionDigits:value % 100 ? 2 : 0}).format(Number(value) / 100);
const timeZone = 'Europe/Moscow';
export const date = value => value ? new Intl.DateTimeFormat('ru-RU',{timeZone,dateStyle:'medium',timeStyle:'short'}).format(new Date(value)) : '—';
export const interval = item => `${date(item.starts_at)} — ${new Intl.DateTimeFormat('ru-RU',{timeZone,timeStyle:'short'}).format(new Date(item.ends_at))}`;
export const statuses = {created:'Создан',awaiting_payment:'Ожидает оплаты',paid:'Оплачен',confirmed:'Подтверждён',assembling:'Собирается',ready:'Готов к передаче',in_delivery:'В доставке',delivered:'Доставлен',cancelled:'Отменён',failed:'Ошибка',pending:'Ожидает',succeeded:'Успешно',sent:'Отправлено',expired:'Срок истёк',refund_required:'Требуется возврат',refunded:'Возврат выполнен',accepted:'Принята',rejected:'Отклонена',proposed:'Предложена',held:'Зарезервировано',committed:'Подтверждено',consumed:'Списано',released:'Освобождено'};
export const badge = value => `<span class="status">${esc(statuses[value] || value)}</span>`;
export const newId = () => crypto.randomUUID();
const storage = localStorage;
export const session = {token:storage.getItem('flower-user'), guest:storage.getItem('flower-cart'), user:null,demo:false};
export const on = new Map();
export const action = (name, handler) => on.set(name,handler);
export const text = (value, fallback = 'Нет данных') => esc(value || fallback);
export const empty = message => `<div class="empty">${esc(message)}</div>`;
export const pageTitle = (title, description = '') => `<a href="#home" class="text-link">← На главную</a><div class="section-heading"><div><h2>${esc(title)}</h2>${description ? `<p>${esc(description)}</p>` : ''}</div></div>`;
export const option = (value,label,selected = false) => `<option value="${esc(value)}" ${selected ? 'selected' : ''}>${esc(label)}</option>`;
export const button = (label, cmd, id = '', extra = '') => `<button type="button" class="button outline" data-action="${cmd}" data-id="${esc(id)}" ${extra}>${esc(label)}</button>`;
export const field = (name,label,value='',attrs='') => `<label>${esc(label)}<input name="${name}" value="${esc(value)}" ${attrs}></label>`;
export const area = (name,label,value='',attrs='') => `<label>${esc(label)}<textarea name="${name}" ${attrs}>${esc(value)}</textarea></label>`;
export const formData = form => Object.fromEntries(new FormData(form));
export function safeUrl(value) {
  try { const url = new URL(value,location.origin); return value && ['http:','https:'].includes(url.protocol) ? url.href : ''; }
  catch { return ''; }
}
export function photo(url,alt='',attrs='') {
  const safe = safeUrl(url);
  return safe ? `<img src="${esc(safe)}" alt="${esc(alt)}" loading="lazy" ${attrs}>` : `<span class="picture-placeholder">${icon('local_florist')}</span>`;
}
export function apiError(error) { return error instanceof Error ? error.message : 'Не удалось выполнить операцию'; }
export async function api(path,{method='GET',body,headers={},publicRequest=false}={}) {
  const init = {method,headers:{...headers}};
  if (!publicRequest && session.token) init.headers.Authorization = `Bearer ${session.token}`;
  else if (!publicRequest && session.guest) init.headers['X-Cart-Token'] = session.guest;
  if (body instanceof URLSearchParams) init.body = body;
  else if (body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(body); }
  let response;
  try { response = await fetch(path,init); }
  catch { throw new Error('Сервер недоступен. Проверьте подключение и повторите запрос.'); }
  if (response.status === 204) return null;
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401 && session.token && path !== '/api/auth/token' && !publicRequest) setToken(null);
    const detail = data.detail;
    const validation = Array.isArray(detail) ? detail.map(item => `${labels[item.loc.at(-1)] || item.loc.at(-1)}: ${translateValidation(item.msg)}`).join(' · ') : '';
    const items = detail?.items?.map(item => item.name).join(', ');
    const error = new Error(validation || (typeof detail === 'string' ? detail : detail?.message) || 'Сервер не смог выполнить запрос');
    if (items) error.message += ` (${items})`;
    error.status = response.status;
    throw error;
  }
  return data;
}
const labels = {phone:'Телефон',email:'Email',buyer_email:'Email покупателя',password:'Пароль',slot_id:'Интервал',quantity:'Количество',name:'Имя',text:'Текст',postal_code:'Индекс'};
function translateValidation(message) {
  if (message.includes('does not match pattern')) return 'проверьте формат';
  if (message.includes('valid email')) return 'укажите корректный email';
  if (message.includes('at least')) return 'значение слишком короткое';
  if (message === 'Field required') return 'заполните поле';
  return message.replace(/^Value error, /,'');
}
export function setToken(token) {
  session.token = token; session.user = null;
  if (token) storage.setItem('flower-user',token); else storage.removeItem('flower-user');
  window.dispatchEvent(new Event('session-change'));
}
let guestCreation;
export async function ensureCart() {
  if (session.token || session.guest) return;
  guestCreation ??= api('/api/cart/guest',{method:'POST',publicRequest:true}).then(data => {
    session.guest = data.cart_token; storage.setItem('flower-cart',session.guest);
  }).finally(() => { guestCreation = null; });
  await guestCreation;
}
export async function cartData() {
  if (!session.token && !session.guest || session.user && session.user.role !== 'customer') return {items:[],subtotal:0,total:0};
  return api('/api/cart');
}
export function updateCount(cart) {
  const count = cart.items.reduce((sum,item) => sum + item.quantity,0);
  $('#cart-count').hidden = !count; $('#cart-count').textContent = count;
}
export function dialog(title,content) {
  $('#modal-title').textContent = title;
  $('#modal-body').innerHTML = content;
  if (!$('#modal').open) $('#modal').showModal();
  return $('#modal-body');
}
export const closeModal = () => { if ($('#modal').open) $('#modal').close(); };
let noticeTimer;
export function notice(message) {
  const box = $('#notice'); box.textContent = message; box.hidden = false;
  clearTimeout(noticeTimer); noticeTimer = setTimeout(() => { box.hidden = true; },4200);
}
export function bindForm(form,run) {
  form.addEventListener('submit',async event => {
    event.preventDefault();
    const message = $('.form-error',form);
    if (message) { message.textContent = ''; message.hidden = true; }
    const submit = event.submitter || $('button[type=submit]',form);
    if (submit) submit.disabled = true;
    try { await run(form,event); }
    catch (error) {
      if (message) { message.textContent = apiError(error); message.hidden = false; }
      else notice(apiError(error));
    }
    finally { if (submit) submit.disabled = false; }
  });
}
export const errorBox = '<p class="error form-error" role="alert" hidden></p>';
export const submit = label => `<button class="button primary" type="submit">${esc(label)}</button>`;
export function confirmForm(title,markup,label,callback) {
  const node = dialog(title,`<form class="form-stack">${markup}${errorBox}${submit(label)}</form>`);
  bindForm($('form',node),callback);
}
