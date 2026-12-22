// 用户管理（仅管理员）
import { api, fmtTime, h, state, table, toast } from '../lib.js';

export async function render(view) {
  const users = await api('/api/users');
  const refresh = () => { view.replaceChildren(); render(view); };
  const update = (name, body) => api(`/api/users/${encodeURIComponent(name)}`, { method: 'PUT', body }).then(refresh).catch((e) => toast(e.message, true));

  const username = h('input', { placeholder: '账号' });
  const password = h('input', { type: 'password', placeholder: '初始密码（至少 8 位）' });
  const role = h('select', {}, h('option', { value: 'user' }, '普通用户'), h('option', { value: 'admin' }, '管理员'));

  view.append(
    h('h2', {}, '用户'),
    h('form', {
      class: 'card row',
      onsubmit: async (event) => {
        event.preventDefault();
        try {
          await api('/api/users', { method: 'POST', body: { username: username.value.trim(), password: password.value, role: role.value } });
          refresh();
        } catch (err) { toast(err.message, true); }
      },
    }, username, password, role, h('button', { class: 'primary', type: 'submit' }, '新建用户')),
    h('div', { class: 'card' }, table([
      ['账号', (u) => u.username],
      ['角色', (u) => (u.role === 'admin' ? '管理员' : '普通用户')],
      ['状态', (u) => (u.disabled ? '已停用' : '正常')],
      ['创建时间', (u) => fmtTime(u.created_at)],
      ['操作', (u) => (u.username === state.user.username ? h('span', { class: 'muted' }, '当前账号') : h('div', { class: 'row' },
        h('button', { onclick: () => update(u.username, { role: u.role === 'admin' ? 'user' : 'admin' }) }, u.role === 'admin' ? '设为普通用户' : '设为管理员'),
        h('button', { onclick: () => update(u.username, { disabled: !u.disabled }) }, u.disabled ? '启用' : '停用'),
        h('button', { onclick: () => { const p = prompt('新密码（至少 8 位）'); if (p) update(u.username, { password: p }); } }, '重置密码')))],
    ], users)));
}
