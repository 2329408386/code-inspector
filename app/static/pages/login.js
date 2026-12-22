import { api, h, state, toast } from '../lib.js';

export function render(view) {
  const username = h('input', { autocomplete: 'username', required: true });
  const password = h('input', { type: 'password', autocomplete: 'current-password', required: true });
  const form = h('form', {
    onsubmit: async (event) => {
      event.preventDefault();
      try {
        const res = await api('/api/auth/login', { method: 'POST', body: { username: username.value, password: password.value } });
        localStorage.setItem('token', res.token);
        state.user = res.user;
        window.dispatchEvent(new Event('login'));
      } catch (err) {
        toast(err.message, true);
      }
    },
  },
  h('label', {}, '账号', username),
  h('label', {}, '密码', password),
  h('button', { class: 'primary', type: 'submit' }, '登录'));
  view.append(h('div', { class: 'card login' }, h('h2', {}, '登录 code-inspector'), form));
  username.focus();
}
