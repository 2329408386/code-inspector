// 入口：登录状态与路由。每个页面是 pages/ 下的一个模块，导出 render(view, ...参数)。
import { api, h, state, toast } from './lib.js';
import * as login from './pages/login.js';
import * as tasks from './pages/tasks.js';
import * as configs from './pages/configs.js';
import * as evals from './pages/evals.js';
import * as users from './pages/users.js';

const routes = {
  login: login.render,
  tasks: tasks.render,
  task: tasks.renderDetail,
  configs: configs.render,
  evals: evals.render,
  eval: evals.renderDetail,
  users: users.render,
};

const view = document.getElementById('view');

function renderHeader() {
  const who = document.getElementById('who');
  who.replaceChildren();
  document.querySelectorAll('[data-admin]').forEach((el) => { el.hidden = state.user?.role !== 'admin'; });
  if (!state.user) return;
  who.append(
    h('span', {}, `${state.user.username}（${state.user.role === 'admin' ? '管理员' : '用户'}）`),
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
window.addEventListener('login', () => { renderHeader(); location.hash = '#/tasks'; });

(async () => {
  if (localStorage.getItem('token')) {
    state.user = await api('/api/auth/me').catch(() => null);
  }
  renderHeader();
  route();
})();
