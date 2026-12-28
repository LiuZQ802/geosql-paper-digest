export function createDashboard({$,api,btn,ico,opt,esc,user,roles,rights,toast}){
  const states={
    all:['全部用户','users'],active:['正常','verified'],pending:['待改密','key'],off:['已停用','blocked']
  };
  const state=m=>!m.active?'off':m.mustChange?'pending':'active';
  const roleKeys=['admin','editor','viewer'];
  const roleIcons={admin:'shield',editor:'pen',viewer:'eye'};
  const avatar=m=>`<span class="u-avatar ${m.role}" aria-hidden="true">${esc(m.username.slice(0,1).toUpperCase())}</span>`;
  const stamp=value=>{
    if(!value)return '<span class="u-muted">尚未登录</span>';
    const date=new Date(value),num=x=>String(x).padStart(2,'0');
    return `<time datetime="${esc(value)}">${date.getFullYear()}-${num(date.getMonth()+1)}-${num(date.getDate())}<small>${num(date.getHours())}:${num(date.getMinutes())}</small></time>`;
  };
  const panel=document.createElement('section');
  panel.id='admin';
  panel.hidden=true;
  panel.setAttribute('aria-label','管理台');
  document.body.append(panel);
  let members=[],tab='users',requestId=0,previousY=0,oldTitle='';
  let search='',status='all',role='',page=1,size=10,sort='createdAt',desc=true;
  const adminButton=(event,name,icon='',value='',cls='')=>`<button class="${cls}" data-console="${event}" data-value="${esc(value)}">${icon?ico(icon):''}${name}</button>`;
  const reset=()=>{status='all';search=role='';page=1};

  function frame(){
    document.title=(tab==='users'?'用户管理':'角色权限')+' · GeoBrief 管理台';
    panel.innerHTML=`<aside class="u-side">
      <div class="u-logo"><img src="./mark.svg" alt="">GeoBrief</div>
      <div class="u-links">
        ${adminButton('tab','用户管理','users','users',tab==='users'?'current':'')}
        ${adminButton('tab','角色权限','shield','rights',tab==='rights'?'current':'')}
      </div>
      ${adminButton('return','返回工作台','left','','u-return')}
    </aside>
    <div class="u-main"><div class="u-top">
      <span>管理台</span>${ico('right')}<strong>${tab==='users'?'用户管理':'角色权限'}</strong>
      <div class="spacer"></div>
      ${adminButton('refresh','刷新','refresh')}
      ${btn('account',avatar(user)+'<span>'+esc(user.username)+'</span>','','','u-profile','我的账号')}
    </div><div class="u-content"></div></div>`;
    if(tab==='rights')return showRoles();
    $('#admin .u-content').innerHTML=`<div class="u-heading"><h1>用户管理</h1>
      ${btn('create-user','创建用户','plus','','primary')}</div>
      <div class="u-stats" aria-label="按账号状态筛选">${Object.entries(states).map(([k,[label,icon]])=>{
        const n=members.filter(m=>k==='all'||state(m)===k).length;
        return adminButton('status',`<span class="stat-icon">${ico(icon)}</span><span>${label}<strong>${n}</strong></span>`,'',k,'u-stat '+k);
      }).join('')}</div>
      <section class="u-table">
        <div class="u-tools">
          <label class="u-search">${ico('search')}<input type="search" id="member-search" placeholder="搜索用户名" aria-label="搜索用户名" value="${esc(search)}" autocomplete="off"></label>
          <select id="member-role" aria-label="筛选角色">${opt('','全部角色',!role)}${roleKeys.map(k=>opt(k,roles[k],role===k)).join('')}</select>
          ${adminButton('reset','重置筛选','','','u-reset')}
        </div>
        <div id="user-results"></div>
        <div class="u-pages"></div>
      </section>`;
    table();
  }
  function table(){
    const list=members.filter(m=>(status==='all'||state(m)===status)&&(!role||role===m.role)
      &&m.username.toLowerCase().includes(search.trim().toLowerCase()));
    list.sort((a,b)=>{
      if(!a[sort]!==!b[sort])return a[sort]?-1:1;
      const cmp=(a[sort]||'').localeCompare(b[sort]||'','zh-CN',{numeric:true});
      return (desc?-1:1)*(cmp||a.id-b.id);
    });
    const pages=Math.max(1,Math.ceil(list.length/size));
    page=Math.min(page,pages);
    const column=(key,name)=>`<th aria-sort="${sort===key?desc?'descending':'ascending':'none'}">
      ${adminButton('sort',name+(sort===key?(desc?' ↓':' ↑'):''),'',key)}</th>`;
    panel.querySelectorAll('.u-stat').forEach(el=>el.setAttribute('aria-pressed',el.dataset.value===status));
    $('.u-reset').hidden=!(search||role||status!=='all');
    $('#user-results').innerHTML=list.length?`<table aria-label="用户列表"><thead><tr>
      ${column('username','用户名')}<th>角色</th><th>账号状态</th>${column('createdAt','创建时间')}
      ${column('lastLogin','最近登录')}<th>操作</th></tr></thead><tbody>
      ${list.slice((page-1)*size,page*size).map(m=>`<tr>
        <td><div class="u-name">${avatar(m)}<b>${esc(m.username)}</b>${m.id===user.id?'<small>我</small>':''}</div></td>
        <td><span class="u-role ${m.role}">${roles[m.role]}</span></td>
        <td><span class="u-state ${state(m)}">${states[state(m)][0]}</span></td>
        <td data-title="创建时间">${stamp(m.createdAt)}</td><td data-title="最近登录">${stamp(m.lastLogin)}</td>
        <td><div class="u-actions">${m.id===user.id?btn('password','修改密码'):
          btn('member-role','更改角色','',m.id)+btn('member-password','重置密码','',m.id)+
          btn('member-active',m.active?'停用':'启用','',m.id,m.active?'u-danger':'')}</div></td>
      </tr>`).join('')}</tbody></table>`:
      `<div class="u-none">${ico('search')}没有符合条件的用户${adminButton('reset','清空筛选')}</div>`;
    $('.u-pages').innerHTML=`<span role="status">共 ${list.length} 位用户</span>
      <select id="page-size" aria-label="每页用户数">${[10,20,50].map(n=>opt(n,n+' 条 / 页',size===n)).join('')}</select>
      <div class="spacer"></div>
      <button data-console="prev" aria-label="上一页" ${page<=1?'disabled':''}>${ico('left')}</button>
      <span>${page} / ${pages}</span>
      <button data-console="next" aria-label="下一页" ${page>=pages?'disabled':''}>${ico('right')}</button>`;
  }
  function showRoles(){
    $('.u-content').innerHTML=`<div class="u-heading"><h1>角色权限</h1></div>
      <div class="u-permissions">${roleKeys.map(k=>`<section>
        <span class="u-avatar ${k}">${ico(roleIcons[k])}</span>
        <div><h2>${roles[k]}</h2><p>${esc(rights[k])}</p></div>
        ${adminButton('members',members.filter(m=>m.role===k).length+' 人'+ico('right'),'',k)}
      </section>`).join('')}</div>
      <p class="u-tip">在用户管理中更改角色后，该用户需要重新登录。每个账号只能查看自己的草稿。</p>`;
  }
  panel.addEventListener('input',e=>{
    if(e.target.id==='member-search'){search=e.target.value;page=1;table()}
  });
  panel.addEventListener('change',e=>{
    if(e.target.id==='member-role')role=e.target.value;
    else if(e.target.id==='page-size')size=Number(e.target.value);
    else return;
    page=1;table();
  });
  panel.addEventListener('click',e=>{
    const control=e.target.closest('[data-console]');
    if(!control)return;
    const {console:event,value}=control.dataset;
    switch(event){
      case 'return':
        if(history.state?.geobriefAdmin)history.back();
        else {history.replaceState(null,'',location.pathname+location.search);close()}
        return;
      case 'refresh':
        control.disabled=true;
        return show().then(()=>toast('用户列表已刷新')).catch(e=>toast(e.message,true)).finally(()=>control.disabled=false);
      case 'tab':tab=value;return frame();
      case 'members':reset();role=value;tab='users';return frame();
      case 'reset':reset();return frame();
      case 'sort':desc=sort===value?!desc:value!=='username';sort=value;page=1;break;
      case 'status':status=value;page=1;break;
      case 'next':page++;break;
      case 'prev':page=Math.max(1,page-1);break;
    }
    table();
  });
  async function show(created=false){
    const serial=++requestId;
    const data=await api('users');
    if(serial!==requestId)return;
    members=data.users;
    if($('#popup').open)$('#popup').close();
    if(panel.hidden){
      previousY=window.scrollY;
      oldTitle=document.title;
      if(location.hash!=='#users')history.pushState({geobriefAdmin:true},'','#users');
      panel.hidden=false;
      window.scrollTo(0,0);
    }
    if(created){reset();sort='createdAt';desc=true;tab='users'}
    frame();
  }
  function close(){
    requestId++;
    if(panel.hidden)return;
    $('#popup').close();
    panel.hidden=true;
    panel.replaceChildren();
    members=[];
    document.title=oldTitle;
    window.scrollTo(0,previousY);
  }
  return {show,close,find:id=>members.find(m=>m.id===Number(id))};
}
