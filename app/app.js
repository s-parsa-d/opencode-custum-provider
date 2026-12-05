'use strict';
const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="manager-token"]').content;
let state = { providers: [], revision: '' };
let editing = false;
let busy = false;
function notice(message, error = false) {
  $('notice').textContent = message;
  $('notice').classList.toggle('error', error);
  $('notice').hidden = false;
}
async function api(path, data) {
  const response = await fetch(path, {
    method: data ? 'POST' : 'GET',
    headers: { 'X-Manager-Token': token, ...(data ? { 'Content-Type': 'application/json' } : {}) },
    ...(data ? { body: JSON.stringify(data) } : {})
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'عملیات انجام نشد.');
  return result;
}
function setBusy(value, message = '') {
  busy = value;
  document.querySelectorAll('button').forEach(button => { button.disabled = value; });
  $('working').textContent = message;
}
function resetForm() {
  $('provider-form').reset();
  editing = false;
  $('provider-id').disabled = false;
  $('form-title').textContent = 'افزودن پروایدر';
  $('clear-key-row').hidden = true;
  $('key-hint').textContent = 'کلید فقط روی همین دستگاه ذخیره می‌شود و دوباره در فرم نمایش داده نمی‌شود.';
  $('key').type = 'password';
  $('show-key').textContent = 'نمایش';
}
function edit(provider) {
  resetForm();
  editing = true;
  $('form-title').textContent = 'ویرایش پروایدر';
  $('provider-id').value = provider.id;
  $('provider-id').disabled = true;
  $('name').value = provider.name;
  $('url').value = provider.url;
  $('protocol').value = provider.protocol || 'chat';
  $('models').value = provider.models.join('\n');
  $('clear-key-row').hidden = !provider.hasKey;
  $('key-hint').textContent = provider.hasKey ? 'کلید ذخیره شده است. برای حفظ آن این فیلد را خالی بگذار؛ برای جایگزینی کلید جدید وارد کن.' : 'برای سرویس بدون احراز هویت می‌توانی کلید را خالی بگذاری.';
  $('default').checked = typeof state.default === 'object' && state.default?.providerID === provider.id;
  $('name').focus();
}
function render() {
  $('providers').replaceChildren();
  if (!state.providers.length) {
    const empty = document.createElement('p');
    empty.className = 'empty';
    empty.textContent = 'هنوز پروایدر سفارشی اضافه نشده است. اولین اتصال را از فرم بساز.';
    $('providers').append(empty);
  }
  for (const provider of state.providers) {
    const card = document.createElement('article');
    card.className = 'provider';
    const name = document.createElement('strong'); name.textContent = provider.name;
    const id = document.createElement('code'); id.textContent = provider.id; id.dir = 'ltr';
    const detail = document.createElement('p'); detail.textContent = `${provider.models.length} مدل · ${provider.hasKey ? 'کلید ذخیره شده' : 'بدون کلید ذخیره‌شده'}`;
    const button = document.createElement('button'); button.type = 'button'; button.className = 'secondary'; button.textContent = 'ویرایش ' + provider.name;
    button.disabled = !provider.protocol;
    if (!provider.protocol) { button.title = 'این پروایدر از نوع دیگری است؛ برای حفظ تنظیمات از این فرم ویرایش نمی‌شود.'; }
    button.addEventListener('click', () => edit(provider));
    card.append(name, id, detail, button);
    $('providers').append(card);
  }
  $('config-path').textContent = state.config;
}
async function refresh() {
  if (busy) return;
  setBusy(true, 'در حال خواندن تنظیمات…');
  try { state = await api('/api/providers'); render(); }
  catch (error) { notice(error.message, true); }
  finally { setBusy(false); }
}
function formData() {
  return {
    id: $('provider-id').value.trim(), name: $('name').value.trim(), url: $('url').value.trim(),
    protocol: $('protocol').value, key: $('key').value, clearKey: $('clear-key').checked,
    models: $('models').value.split('\n'), default: $('default').checked,
    revision: state.revision, editing
  };
}
$('new').addEventListener('click', () => { resetForm(); $('provider-id').focus(); });
$('refresh').addEventListener('click', refresh);
$('show-key').addEventListener('click', () => {
  const visible = $('key').type === 'password';
  $('key').type = visible ? 'text' : 'password';
  $('show-key').textContent = visible ? 'پنهان' : 'نمایش';
});
$('fetch-models').addEventListener('click', async () => {
  if (busy || !$('url').reportValidity()) return;
  if (!$('url').value.trim()) return;
  setBusy(true, 'در حال دریافت فهرست مدل‌ها…');
  try {
    const result = await api('/api/models', formData());
    $('models').value = result.models.join('\n');
    notice(result.message + ' مدل‌های موردنیازت را نگه دار و ذخیره کن.');
  } catch (error) { notice(error.message, true); }
  finally { setBusy(false); }
});
$('provider-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (busy) return;
  setBusy(true, 'در حال ذخیره و اعمال تنظیمات…');
  try {
    state = await api('/api/save', formData());
    render(); resetForm();
    notice(state.reloaded ? 'پروایدر ذخیره شد و تنظیمات OpenCode دوباره بارگذاری شد. حالا مدل را در OpenCode انتخاب کن.' : 'پروایدر ذخیره شد؛ بارگذاری خودکار انجام نشد. OpenCode را دوباره باز کن.');
  } catch (error) { notice(error.message, true); }
  finally { setBusy(false); }
});
refresh();
