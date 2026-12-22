/* =====================================================================
   舞台纸感 · 页面框架渲染与交互
   - 按 body[data-app] 渲染 admin 侧栏 / student 顶部导航 / teacher 窄侧栏
   - 按 ?p=key 或 .page.on 切换页面
   ===================================================================== */

const NAV = {
  admin: [
    { group: '工作台', items: [{ k: 'dashboard', t: '控制台', i: '◉' }] },
    { group: '教务', items: [
      { k: 'courses', t: '课程管理', i: '▤' },
      { k: 'schedules', t: '排期管理', i: '▣' },
      { k: 'classrooms', t: '教室管理', i: '▦' },
      { k: 'bookings', t: '预约管理', i: '✎', c: '12' },
      { k: 'roll-call', t: '签到点名', i: '✓' },
    ]},
    { group: '人员', items: [
      { k: 'students', t: '学员管理', i: '☺' },
      { k: 'teachers', t: '教师管理', i: '☖' },
      { k: 'users', t: '用户管理', i: '◍' },
      { k: 'roles', t: '角色权限', i: '⚿' },
    ]},
    { group: '经营', items: [
      { k: 'card-types', t: '卡产品管理', i: '◎' },
      { k: 'membership', t: '会员卡管理', i: '▧' },
      { k: 'home-config', t: '小程序首页', i: '❖' },
    ]},
    { group: '系统', items: [{ k: 'tenant', t: '机构设置', i: '⚙' }] },
  ],
  teacher: [
    { group: '教学', items: [
      { k: 'schedule', t: '我的课表', i: '▣' },
      { k: 'courses', t: '我的课程', i: '▤' },
      { k: 'course-create', t: '新建课程', i: '＋' },
      { k: 'students', t: '我的学员', i: '☺' },
    ]},
    { group: '账户', items: [{ k: 'profile', t: '个人资料', i: '◍' }] },
  ],
  student: [
    { k: 'courses', t: '课程' },
    { k: 'course-detail', t: '课程详情' },
    { k: 'schedule', t: '约课' },
    { k: 'my-bookings', t: '我的预约' },
    { k: 'membership', t: '我的课卡' },
    { k: 'profile', t: '个人中心' },
  ],
};

const TITLE = {
  // admin
  dashboard: ['控制台', '总览'],
  courses: ['课程管理', '教务'],
  schedules: ['排期管理', '教务'],
  classrooms: ['教室管理', '教务'],
  bookings: ['预约管理', '教务'],
  'roll-call': ['签到点名', '教务'],
  students: ['学员管理', '人员'],
  teachers: ['教师管理', '人员'],
  users: ['用户管理', '人员'],
  roles: ['角色权限', '人员'],
  'card-types': ['卡产品管理', '经营'],
  membership: ['会员卡管理', '经营'],
  'home-config': ['小程序首页', '经营'],
  tenant: ['机构设置', '系统'],
  // student
  'course-detail': ['课程详情', '课程'],
  schedule: ['约课', '自助'],
  'my-bookings': ['我的预约', '自助'],
  profile: ['个人中心', '账户'],
  // teacher
  'course-create': ['新建课程', '教学'],
};

const BRAND = {
  admin: { name: '约课管理', sub: 'DANCE STUDIO', seal: '舞' },
  teacher: { name: '教师工作台', sub: 'TEACHER', seal: '师' },
  student: { name: '舞蹈约课', sub: 'DANCE CLASS', seal: '舞' },
};

function esc(s) { return String(s); }

function renderSide(app) {
  const side = document.getElementById('side');
  if (!side) return;
  const brand = BRAND[app];
  const groups = NAV[app].map(g => {
    const items = g.items.map(it => `
      <div class="nav-item" data-nav="${it.k}">
        <span class="ico">${it.i}</span>${it.t}
        ${it.c ? `<span class="cnt">${it.c}</span>` : ''}
      </div>`).join('');
    return `<div class="nav-group">${g.group}</div>${items}`;
  }).join('');
  side.innerHTML = `
    <div class="brand">
      <div class="seal">${brand.seal}</div>
      <div>
        <div class="brand-name">${brand.name}</div>
        <div class="brand-sub">${brand.sub}</div>
      </div>
    </div>
    <div class="nav">${groups}</div>
    <div class="side-foot">舞台纸感 v1 · <b>DESIGN SYSTEM</b></div>`;
}

function renderTopnav(app) {
  const side = document.getElementById('side');
  if (!side) return;
  const brand = BRAND.student;
  side.innerHTML = `
    <div class="brand">
      <div class="seal" style="width:32px;height:32px;font-size:18px">${brand.seal}</div>
      <div>
        <div class="brand-name">${brand.name}</div>
        <div class="brand-sub">${brand.sub}</div>
      </div>
    </div>
    <div class="nav-links">
      ${NAV.student.map(it => `<a data-nav="${it.k}">${it.t}</a>`).join('')}
    </div>
    <div class="top-right" style="margin-left:auto">
      <div class="search-mini">⌕ 搜索课程<kbd>⌘K</kbd></div>
      <div class="user"><span class="avatar">林</span>林小满</div>
    </div>`;
}

function renderTopbar(app, key) {
  const bar = document.getElementById('topbar');
  if (!bar) return;
  const meta = TITLE[key] || ['页面', ''];
  const right = app === 'admin'
    ? `<div class="top-right">
         <div class="search-mini">⌕ 全局搜索<kbd>⌘K</kbd></div>
         <button class="icon-btn" title="消息">◔</button>
         <div class="user"><span class="avatar">高</span>高离</div>
       </div>`
    : `<div class="top-right">
         <button class="icon-btn" title="消息">◔</button>
         <div class="user"><span class="avatar">陈</span>陈老师</div>
       </div>`;
  bar.innerHTML = `
    <div class="crumb">☰　首页 <i>/</i> ${meta[1]} <i>/</i> <b>${meta[0]}</b></div>
    ${right}`;
}

function switchPage(app, key, push) {
  document.querySelectorAll('.page').forEach(p => p.classList.toggle('on', p.id === 'page-' + key));
  document.querySelectorAll('[data-nav]').forEach(n => n.classList.toggle('on', n.dataset.nav === key));
  if (app !== 'student') renderTopbar(app, key);
  if (push) {
    const url = new URL(location.href);
    url.searchParams.set('p', key);
    history.replaceState(null, '', url);
  }
  window.scrollTo(0, 0);
}

function init() {
  const app = document.body.dataset.app || 'admin';
  if (app === 'student') { renderTopnav(app); } else { renderSide(app); }

  const pages = [...document.querySelectorAll('.page')].map(p => p.id.replace('page-', ''));
  let key = new URLSearchParams(location.search).get('p');
  if (!key || !pages.includes(key)) {
    const active = document.querySelector('.page.on');
    key = active ? active.id.replace('page-', '') : pages[0];
  }
  switchPage(app, key, false);

  document.querySelectorAll('[data-nav]').forEach(n => {
    n.addEventListener('click', () => switchPage(app, n.dataset.nav, true));
  });

  // 交互演示：抽屉 / 弹窗 / 选项卡 / 开关
  document.querySelectorAll('[data-drawer]').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.drawer').forEach(d => d.classList.remove('on'));
      const d = document.getElementById(btn.dataset.drawer);
      if (d) d.classList.add('on');
      document.querySelectorAll('.mask').forEach(m => m.classList.add('on'));
    });
  });
  document.querySelectorAll('[data-modal]').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.modal').forEach(d => d.classList.remove('on'));
      const m = document.getElementById(btn.dataset.modal);
      if (m) m.classList.add('on');
      document.querySelectorAll('.mask').forEach(x => x.classList.add('on'));
    });
  });
  document.querySelectorAll('.mask, [data-close]').forEach(el => {
    el.addEventListener('click', () => {
      document.querySelectorAll('.drawer, .modal').forEach(d => d.classList.remove('on'));
      document.querySelectorAll('.mask').forEach(m => m.classList.remove('on'));
    });
  });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    document.querySelectorAll('.drawer, .modal').forEach(d => d.classList.remove('on'));
    document.querySelectorAll('.mask').forEach(m => m.classList.remove('on'));
  });

  document.querySelectorAll('.tabs').forEach(tabs => {
    tabs.querySelectorAll('span').forEach(t => t.addEventListener('click', () => {
      tabs.querySelectorAll('span').forEach(x => x.classList.remove('on'));
      t.classList.add('on');
    }));
  });
  document.querySelectorAll('.switch').forEach(s => s.addEventListener('click', () => s.classList.toggle('on')));
  document.querySelectorAll('.check').forEach(c => c.addEventListener('click', () => c.classList.toggle('on')));

  // 静态渲染模式（截图用）
  if (new URLSearchParams(location.search).get('still') === '1') document.body.classList.add('still');
}

document.addEventListener('DOMContentLoaded', init);
