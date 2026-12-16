import { $, all, esc, icon, money, api, session, action, on, button, option, photo, empty, pageTitle,
  dialog, closeModal, notice, setToken, ensureCart, updateCount, cartData, formData, field, errorBox, submit,
  bindForm, apiError } from './core.js';
import { showCheckout, showOrders, showOrder } from './orders.js';
import { showStaff } from './staff.js';

let category = '', catalogOffset = 0, catalogVersion = 0;
let favorites = new Set();
let searchTimer;
const catalogLimit = 12;
const page = $('#page');

async function getFavorites() {
  favorites = new Set(session.user?.role === 'customer' ? (await api('/api/favorites')).map(item => item.id) : []);
}
async function categories() {
  const rows = await api('/api/catalog/categories',{publicRequest:true});
  $('#categories').innerHTML = [{id:'',name:'Все цветы'},...rows].map(row =>
    `<button class="tab ${String(row.id) === category ? 'selected' : ''}" data-action="category" data-id="${esc(row.id)}">${esc(row.name)}</button>`).join('');
}
async function loadCatalog(reset = true) {
  if (reset) catalogOffset = 0;
  const version = ++catalogVersion;
  const filter = formData($('#filters'));
  const query = new URLSearchParams({sort:$('#sort').value,limit:catalogLimit,offset:catalogOffset});
  if (category) query.set('category_id',category);
  if ($('#search').value.trim()) query.set('q',$('#search').value.trim());
  for (const key of ['min_price','max_price']) if (filter[key]) query.set(key,Math.round(Number(filter[key]) * 100));
  for (const key of ['occasion','color']) if (filter[key]) query.set(key,filter[key]);
  if (filter.available) query.set('available','true');
  try {
    const result = await api(`/api/catalog/products?${query}`,{publicRequest:true});
    if (version !== catalogVersion) return;
    $('#products').innerHTML = result.items.length ? result.items.map(card).join('') : empty(result.message || 'Товары не найдены');
    $('#catalog-pagination').innerHTML = result.total > catalogLimit ?
      `${button('Назад','catalog-page',-catalogLimit,catalogOffset ? '' : 'disabled')}<span>${catalogOffset + 1}–${Math.min(catalogOffset + catalogLimit,result.total)} из ${result.total}</span>${button('Далее','catalog-page',catalogLimit,catalogOffset + catalogLimit >= result.total ? 'disabled' : '')}` : '';
  } catch (error) { if (version === catalogVersion) { $('#products').innerHTML = empty(apiError(error)); $('#catalog-pagination').replaceChildren(); } }
}
function card(item) {
  const starred = favorites.has(item.id);
  return `<article class="product-card"><button class="product-image" data-action="product" data-id="${item.id}" aria-label="${esc(item.name)}">${photo(item.photo,item.name)}</button>
    <button class="icon-btn heart ${starred ? 'active' : ''}" data-action="favorite" data-id="${item.id}" aria-label="${starred ? 'Убрать из избранного' : 'Добавить в избранное'}" aria-pressed="${starred}">${icon('favorite')}</button>
    <div class="product-copy"><span class="product-category">${esc(item.category)}</span><button class="product-title" data-action="product" data-id="${item.id}">${esc(item.name)}</button>
    <div class="product-bottom"><span class="price">${money(item.price)}</span><button class="button outline" data-action="add" data-id="${item.id}" ${item.available ? '' : 'disabled'}>${item.available ? 'В корзину' : 'Нет в наличии'}</button></div></div></article>`;
}
function cartLine(item) {
  return `<div class="cart-line">${photo(item.photo,item.name)}<div><strong>${esc(item.name)}</strong><p>${item.available ? money(item.unit_price) : 'Недоступно'}</p>${item.custom_recipe ? button('Изменить состав','edit-bouquet',item.id) : ''}</div>
    <div class="row"><span class="quantity"><button class="icon-btn" data-action="qty" data-id="${item.id}" data-qty="${item.quantity-1}" aria-label="Уменьшить количество" ${item.quantity===1?'disabled':''}>${icon('remove')}</button><output>${item.quantity}</output><button class="icon-btn" data-action="qty" data-id="${item.id}" data-qty="${item.quantity+1}" aria-label="Увеличить количество">${icon('add')}</button></span><button class="icon-btn" data-action="remove" data-id="${item.id}" aria-label="Удалить позицию">${icon('delete')}</button></div></div>`;
}
async function showCart(initial) {
  const cart = initial || await cartData(); updateCount(cart);
  if (!cart.items.length) { dialog('Корзина',`${empty('Ваша корзина пока пуста')}<p style="margin-top:14px"><a class="button primary" href="#catalog" data-close>Перейти в каталог</a></p>`); return; }
  dialog('Корзина',`<div class="stack">${cart.items.map(cartLine).join('')}<div class="money-row summary-total"><span>Стоимость товаров</span><strong>${money(cart.subtotal)}</strong></div><p>Стоимость доставки рассчитаем при оформлении.</p>
    ${cart.can_checkout ? '<a href="#checkout" class="button primary" data-close>Оформить заказ</a>' : '<p class="error">Проверьте количество и удалите недоступные позиции.</p>'}</div>`);
}
async function addItem(body) {
  if (session.user && session.user.role !== 'customer') throw new Error('Корзина доступна покупателю. Войдите под аккаунтом покупателя.');
  await ensureCart();
  const cart = await api('/api/cart/items?increment=true',{method:'POST',body}); updateCount(cart); notice('Добавлено в корзину'); return cart;
}
async function showProduct(id,index=0) {
  const item = await api(`/api/catalog/products/${id}`,{publicRequest:true});
  const reviews = await api(`/api/reviews?product_id=${id}&limit=6`,{publicRequest:true});
  const pics = item.photos || [];
  dialog(item.name,`<div class="stack"><div class="detail-product"><div>${photo(pics[index],item.name)}${pics.length > 1 ? `<div class="row">${pics.map((_,i) => button(String(i+1),'product-photo',item.id,`data-index="${i}"`)).join('')}</div>` : ''}</div>
    <div class="stack"><p>${esc(item.description)}</p><ul class="order-items">${item.components.map(line => `<li>${esc(line.name)} × ${line.quantity}${line.substitutions.length ? `<br><small>Возможна замена: ${esc(line.substitutions.map(s=>s.name).join(', '))}</small>` : ''}</li>`).join('')}</ul><p class="field-note">${esc(item.warning)}</p><div class="row"><strong>${money(item.price)}</strong><button class="button primary" data-action="add" data-id="${id}" ${item.available ? '' : 'disabled'}>${item.available ? 'В корзину' : 'Нет в наличии'}</button></div></div></div>
    ${reviews.length ? `<section class="stack"><h3>Отзывы</h3>${reviews.map(review => `<p><strong>${review.rating} из 5</strong> · ${esc(review.text)}</p>`).join('')}</section>` : ''}</div>`);
}
function showAuth(register = false) {
  const demo = session.demo && !register ? `<div class="demo-box"><small>Заполнить форму учебным аккаунтом</small><div class="row">${['Покупатель','Администратор','Флорист','Курьер'].map((role,i)=>button(role,'demo-login',['buyer','admin','florist','courier'][i])).join('')}</div></div>` : '';
  const content = dialog(register ? 'Создать аккаунт' : 'Войти в аккаунт',`<form id="auth-form" class="form-stack">${register ? field('name','Имя','','required minlength="2" maxlength="160" autocomplete="name"') : ''}${field('email','Email','','required type="email" autocomplete="username"')}${field('password','Пароль','','required type="password" maxlength="128"' + (register ? ' minlength="10" autocomplete="new-password"' : ' autocomplete="current-password"'))}${errorBox}${submit(register ? 'Зарегистрироваться' : 'Войти')}${demo}
    <button type="button" class="text-link" data-action="${register ? 'sign-in' : 'register'}">${register ? 'У меня уже есть аккаунт' : 'Создать аккаунт'}</button></form>`);
  bindForm($('form',content),async form => {
    const data = formData(form);
    if (register) await api('/api/auth/register',{method:'POST',body:data,publicRequest:true});
    const auth = await api('/api/auth/token',{method:'POST',body:new URLSearchParams({username:data.email,password:data.password}),publicRequest:true});
    setToken(auth.access_token); session.user = await api('/api/auth/me'); closeModal(); await refreshSession();
    if (session.user.role !== 'customer') location.hash = 'staff'; else await route();
    notice(`Вы вошли как ${session.user.name}`);
  });
}
async function favoritesPage() {
  if (!session.user) { showAuth(); return; }
  if (session.user.role !== 'customer') throw new Error('Избранное доступно аккаунту покупателя');
  location.hash = 'favorites';
}
async function showFavorites() {
  if (!session.user) { page.innerHTML = `${pageTitle('Избранное')}${button('Войти','account')}`; return; }
  const data = await api('/api/favorites');
  page.innerHTML = `${pageTitle('Избранное')}<div class="product-grid">${data.length ? data.map(item => card({...item,available:true,category:'Избранное'})).join('') : empty('Сохраните понравившийся букет, нажав на сердце в каталоге.')}</div>`;
}
async function builder(editId=null) {
  const [config,cart] = await Promise.all([api('/api/catalog/custom-bouquets/components',{publicRequest:true}),editId ? cartData() : Promise.resolve(null)]);
  const current = cart?.items.find(item => item.id === editId);
  page.innerHTML = `${pageTitle(current ? 'Изменить букет' : 'Соберите свой букет',`Выберите от ${config.min_stems} до ${config.max_stems} стеблей и упаковку.`)}
    <form id="builder-form" class="two-col"><div class="panel stack"><h3>Цветы и материалы</h3>${config.components.length ? config.components.map(item => `<div class="staff-row"><div><strong>${esc(item.name)}</strong><p>${money(item.unit_price)} за шт. · доступно ${item.available_quantity}</p></div><label>Количество<input name="sku-${item.id}" type="number" value="${current?.custom_recipe.find(row=>row.sku_id===item.id)?.quantity || 0}" min="0" max="${Math.min(item.available_quantity,1000)}" style="width:84px" aria-label="Количество: ${esc(item.name)}"></label></div>`).join('') : empty('Компоненты пока недоступны')}</div>
    <div class="panel stack"><h3>Ваш букет</h3><div class="money-row"><span>Работа флориста</span><span>${money(config.assembly_fee)}</span></div><div class="money-row summary-total"><span>Предварительно</span><strong id="builder-total">${money(config.assembly_fee)}</strong></div><p id="builder-status" class="field-note"></p>${errorBox}${submit(current ? 'Сохранить состав' : 'Добавить в корзину')}</div></form>`;
  const form = $('#builder-form');
  const selected = () => config.components.map(item => ({sku_id:item.id,quantity:Number(form.elements[`sku-${item.id}`].value)})).filter(item => item.quantity > 0);
  let timer, revision=0;
  const recalc = () => {
    const components = selected(); const next = ++revision;
    $('#builder-total',form).textContent = money(config.assembly_fee + components.reduce((sum,item)=>sum+config.components.find(sku=>sku.id===item.sku_id).unit_price*item.quantity,0));
    $('#builder-status',form).textContent = ''; clearTimeout(timer);
    if (components.length) timer=setTimeout(async () => {
      const status=$('#builder-status',form);
      try { const quote=await api('/api/catalog/custom-bouquets/quote',{method:'POST',body:{components},publicRequest:true}); if(next===revision) status.textContent=quote.available?'Компоненты есть в наличии':'Части компонентов не хватает'; }
      catch(error){ if(next===revision) status.textContent=apiError(error); }
    },300);
  };
  form.addEventListener('input',recalc); recalc();
  bindForm(form,async () => {
    const components=selected();
    if (!components.length) throw new Error('Выберите компоненты букета');
    if (current) { const result=await api(`/api/cart/items/${editId}`,{method:'PATCH',body:{quantity:current.quantity,components}}); await showCart(result); }
    else { await addItem({components,quantity:1}); await showCart(); }
  });
}
async function refreshSession() {
  if (session.token && !session.user) {
    try { session.user=await api('/api/auth/me'); } catch { setToken(null); }
  }
  $('#staff-nav').hidden = !session.user || session.user.role === 'customer';
  $('#account-button').classList.toggle('active',Boolean(session.user));
  await Promise.allSettled([getFavorites().then(()=>loadCatalog(false)),cartData().then(updateCount)]);
}
let routeRevision = 0;
export async function route() {
  const version=++routeRevision;
  const [view,id,detail] = location.hash.slice(1).split('/');
  const home = !view || ['home','catalog'].includes(view);
  $('#storefront').hidden = !home; page.hidden = home;
  if (home) {
    if (view === 'catalog') requestAnimationFrame(()=>$('#catalog').scrollIntoView());
    else if (view === 'home') window.scrollTo(0,0);
    return;
  }
  window.scrollTo(0,0); page.innerHTML = empty('Загрузка…');
  const target=document.createElement('div');
  try {
    if (view==='bouquet') { if(version===routeRevision) await builder(id ? Number(id) : null); return; }
    if (view==='checkout') await showCheckout(target);
    else if (view==='orders' && id) await showOrder(target,id);
    else if (view==='orders') await showOrders(target);
    else if (view==='favorites') { if(version===routeRevision) await showFavorites(); return; }
    else if (view==='staff') await showStaff(target,id,detail);
    else { location.hash='home'; return; }
    if (version===routeRevision) page.replaceChildren(...target.childNodes);
  } catch(error) { if(version===routeRevision) page.innerHTML=pageTitle('Не удалось загрузить страницу')+empty(apiError(error)); }
}
action('close',closeModal);
action('search',async()=>{ location.hash='catalog'; await route(); $('#search').focus({preventScroll:true}); });
action('cart',()=>showCart());
action('add',node=>addItem({product_id:Number(node.dataset.id),quantity:1}));
action('qty',async node=>showCart(await api(`/api/cart/items/${node.dataset.id}`,{method:'PATCH',body:{quantity:Number(node.dataset.qty)}})));
action('remove',async node=>showCart(await api(`/api/cart/items/${node.dataset.id}`,{method:'DELETE'})));
action('edit-bouquet',node=>{ closeModal(); location.hash=`bouquet/${node.dataset.id}`; });
action('category',node=>{ category=node.dataset.id; all('#categories .tab').forEach(tab=>tab.classList.toggle('selected',tab===node)); return loadCatalog(); });
action('catalog-page',node=>{catalogOffset=Math.max(0,catalogOffset+Number(node.dataset.id)); return loadCatalog(false);});
action('filters',node=>{ const filter=$('#filters'); filter.hidden=!filter.hidden; node.setAttribute('aria-expanded',String(!filter.hidden)); });
action('product',node=>showProduct(node.dataset.id));
action('product-photo',node=>showProduct(node.dataset.id,Number(node.dataset.index)));
action('favorite',async node=>{ if (!session.user) { showAuth(); return; } if(session.user.role!=='customer') throw new Error('Войдите как покупатель');
  const id=Number(node.dataset.id); const was=favorites.has(id); await api(`/api/favorites/${id}`,{method:was?'DELETE':'PUT'}); if(was) favorites.delete(id); else favorites.add(id);
  notice(was?'Удалено из избранного':'Добавлено в избранное'); await loadCatalog(false); if(location.hash==='#favorites') await showFavorites(); });
action('favorites',favoritesPage);
action('account',()=>session.user ? dialog('Личный кабинет',`<div class="stack"><strong>${esc(session.user.name)}</strong><p>${esc(session.user.email)}</p><a class="button primary" href="#${session.user.role==='customer'?'orders':'staff'}" data-close>${session.user.role==='customer'?'Мои заказы':'Рабочий кабинет'}</a>${button('Выйти','logout')}</div>`) : showAuth());
action('sign-in',()=>showAuth()); action('register',()=>showAuth(true));
action('demo-login',node=>{ const form=$('#auth-form'); form.elements.email.value=`${node.dataset.id}@flowershop.dev`; form.elements.password.value='FlowerDemo123!'; });
action('logout',async()=>{setToken(null); closeModal(); location.hash='home'; await refreshSession(); notice('Вы вышли из аккаунта');});
action('delivery',()=>dialog('Доставка и оплата',`<div class="stack"><p>Доставляем по Санкт-Петербургу и доступным зонам Ленинградской области. Тариф зависит от индекса и выбранного интервала.</p><p>В корзине можно оформить доставку другому человеку и добавить текст открытки. После оформления появится ссылка на оплату.</p>${session.demo ? '<p class="field-note">В учебном режиме подтверждение оплаты выполняет администратор.</p>' : ''}</div>`));
document.addEventListener('click',async event=>{
  const node=event.target.closest('[data-action]');
  if(event.target.closest('[data-close]')) closeModal();
  if(!node || node.disabled || !on.has(node.dataset.action)) return;
  event.preventDefault();
  const isButton=node instanceof HTMLButtonElement;
  if(isButton) node.disabled=true;
  try { await on.get(node.dataset.action)(node); } catch(error) { notice(apiError(error)); }
  finally { if(isButton) node.disabled=false; }
});
$('#search').addEventListener('input',()=>{ clearTimeout(searchTimer); searchTimer=setTimeout(()=>loadCatalog(),230); });
$('#sort').addEventListener('change',()=>loadCatalog());
$('#filters').addEventListener('change',()=>loadCatalog());
$('#filters').addEventListener('reset',()=>setTimeout(()=>loadCatalog(),0));
window.addEventListener('hashchange',()=>{closeModal(); void route();});
window.addEventListener('session-change',()=>{ if (!session.token) {$('#staff-nav').hidden=true; $('#account-button').classList.remove('active');} });
await Promise.allSettled([api('/health',{publicRequest:true}).then(data=>{session.demo=data.demo_mode;}),categories().catch(error=>notice(apiError(error))),refreshSession()]);
await route();
