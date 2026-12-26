// 入口：登录状态、路由、登录页与用户管理页。其余页面各是一个模块，导出 render(view, ...参数)。
import { api, fmtTime, h, pageHead, section, state, table, toast } from './lib.js';
import * as taskdetail from './taskdetail.js';
import * as tasks from './tasks.js';
import * as configs from './configs.js';
import * as evals from './evals.js';
import * as guide from './guide.js';
import * as stats from './stats.js';

function renderLogin(view) {
  const username = h('input', { autocomplete: 'username', required: true });
  const password = h('input', { type: 'password', autocomplete: 'current-password', required: true });
  const form = h('form', {
    onsubmit: async (event) => {
      event.preventDefault();
      try {
        const res = await api('/api/auth/login', {
          method: 'POST', body: { username: username.value, password: password.value },
        });
        localStorage.setItem('token', res.token);
        state.user = res.user;
        renderHeader();
        location.hash = '#/tasks';
      } catch (err) {
        toast(err.message, true);
      }
    },
  },
  h('label', {}, '账号', username),
  h('label', {}, '密码', password),
  h('button', { class: 'primary', type: 'submit' }, '登录'));
  view.append(h('div', { class: 'login-wrap' }, h('div', { class: 'card login' },
    h('div', { class: 'logo', style: 'margin-bottom:18px' }, 'code-inspector'),
    h('h2', {}, '欢迎回来'), h('p', {}, '工具扫描 + LLM 直扫 + Agent 复核，只把真正有意义的问题交给你。'), form)));
  username.focus();
}

// 用户管理（仅管理员）
async function renderUsers(view) {
  const users = await api('/api/users');
  const refresh = () => { view.replaceChildren(); renderUsers(view); };
  const resetPassword = (u) => {
    const password = prompt('新密码（至少 8 位）');
    if (password) update(u.username, { password });
  };
  const userActions = (u) => h('div', { class: 'row' },
    h('button', { onclick: () => update(u.username, { role: u.role === 'admin' ? 'user' : 'admin' }) },
      u.role === 'admin' ? '设为普通用户' : '设为管理员'),
    h('button', { onclick: () => update(u.username, { disabled: !u.disabled }) }, u.disabled ? '启用' : '停用'),
    h('button', { onclick: () => resetPassword(u) }, '重置密码'));
  const update = (name, body) => api(`/api/users/${encodeURIComponent(name)}`, { method: 'PUT', body })
    .then(refresh).catch((e) => toast(e.message, true));

  const username = h('input', { placeholder: '账号' });
  const password = h('input', { type: 'password', placeholder: '初始密码（至少 8 位）' });
  const role = h('select', {}, h('option', { value: 'user' }, '普通用户'), h('option', { value: 'admin' }, '管理员'));

  view.append(
    pageHead('用户', '管理员可以新建账号、调整角色、停用账号和重置密码。'),
    h('form', {
      class: 'card row',
      onsubmit: async (event) => {
        event.preventDefault();
        try {
          await api('/api/users', {
            method: 'POST', body: { username: username.value.trim(), password: password.value, role: role.value },
          });
          refresh();
        } catch (err) { toast(err.message, true); }
      },
    }, username, password, role, h('button', { class: 'primary', type: 'submit' }, '新建用户')),
    section('全部用户', `${users.length} 个`, table([
      ['账号', (u) => h('b', {}, u.username)],
      ['角色', (u) => (u.role === 'admin' ? '管理员' : '普通用户')],
      ['状态', (u) => (u.disabled ? '已停用' : '正常')],
      ['创建时间', (u) => fmtTime(u.created_at)],
      ['操作', (u) => (u.username === state.user.username ? h('span', { class: 'muted' }, '当前账号') : userActions(u))],
    ], users), { flush: true }));
}

const routes = {
  login: renderLogin,
  tasks: tasks.render,
  task: taskdetail.renderDetail,
  stats: stats.render,
  configs: configs.render,
  evals: evals.render,
  eval: evals.renderDetail,
  users: renderUsers,
  guide: guide.render,
};

const view = document.getElementById('view');

function renderHeader() {
  const who = document.getElementById('who');
  who.replaceChildren();
  document.querySelectorAll('[data-admin]').forEach((el) => { el.hidden = state.user?.role !== 'admin'; });
  if (!state.user) return;
  who.append(
    h('span', { class: 'avatar' }, state.user.username.slice(0, 1).toUpperCase()),
    h('span', {}, state.user.username,
      h('span', { class: 'muted' }, ` · ${state.user.role === 'admin' ? '管理员' : '用户'}`)),
    h('button', {
      onclick: async () => {
        await api('/api/auth/logout', { method: 'POST' }).catch(() => {});
        localStorage.removeItem('token');
        state.user = null;
        renderHeader();
        location.hash = '#/login';
      },
    }, '退出'),
  );
}

async function route() {
  document.querySelectorAll('.modal-overlay').forEach((m) => m.remove());     // 换页时关掉上一页的弹窗
  const [name = 'tasks', ...args] = location.hash.replace(/^#\/?/, '').split('/');
  if (!state.user && name !== 'login') {
    location.hash = '#/login';
    return;
  }
  document.querySelectorAll('#nav a').forEach((a) => a.classList.toggle('active', name.startsWith(a.dataset.route)));
  view.replaceChildren();
  try {
    await (routes[name] || routes.tasks)(view, ...args.map(decodeURIComponent));
  } catch (err) {
    toast(err.message, true);
  }
}

window.addEventListener('hashchange', route);

(async () => {
  if (localStorage.getItem('token')) {
    state.user = await api('/api/auth/me').catch(() => null);
  }
  renderHeader();
  route();
})();
