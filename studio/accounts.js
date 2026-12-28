// Team sessions are held in an HttpOnly cookie. Never cache credentials or draft data here.
export function createAccounts({$, api, esc, btn, ico, opt, modal, toast, open}){
  const roles={viewer:'读者',editor:'编辑',admin:'管理员'};
  const rights={
    viewer:'可以搜索、阅读和收藏论文。',
    editor:'可以阅读、收藏论文，使用团队模型起草推文，管理和导出自己的图文草稿。',
    admin:'拥有编辑权限，还可以创建账号、修改角色、重置密码或停用账号。'
  };
  const roleGuide='<div class="permissions">'+Object.keys(roles).map(role=>
    '<p><b>'+roles[role]+'</b><span>'+rights[role]+'</span></p>').join('')+'</div>';
  const time=value=>value?new Date(value).toLocaleString('zh-CN',{dateStyle:'medium',timeStyle:'short'}):'尚未登录';
  const username=`<label>用户名<input name="username" autocomplete="username" required minlength="3" maxlength="32"
      pattern="[a-zA-Z0-9._\\-]{3,32}" title="3 至 32 位英文字母、数字、点、短横线或下划线"
      autocapitalize="none" spellcheck="false" placeholder="请输入用户名"></label>`;
  const password=(name,label,current=false)=>`<label>${label}<input type="password" name="${name}" required
      autocomplete="${current?'current':'new'}-password" placeholder="${current?'请输入'+label:'12 至 128 个字符'}"></label>`;
  const replacement=label=>password('password',label)+password('repeat','确认'+label);
  const changeFields=()=>`<input type="hidden" name="username" value="${esc(user.username)}" autocomplete="username">`+
    password('current','当前密码',true)+replacement('新密码');
  const chooseRole=role=>`<label>角色<select name="role">${Object.entries(roles).map(([value,label])=>
    opt(value,label,value===role)).join('')}</select></label>`;
  const errorBox='<p class="account-error" role="alert" hidden></p>';
  const channel='BroadcastChannel' in window?new BroadcastChannel('geoBrief:session'):null;
  let user, leaving=false, members=[];

  // Drop every in-memory draft and pending edit on logout or a change in another tab.
  function leave(notice='登录已过期，请重新登录。'){
    if(leaving)return;
    leaving=true;
    document.body.hidden=true;
    history.replaceState({notice},'');
    location.reload();
  }
  if(channel)channel.onmessage=()=>leave('浏览器中的登录状态已更新。');
  window.addEventListener('pageshow',event=>{if(event.persisted)leave('')});
  $('#popup').addEventListener('close',()=>{
    if(!$('#popup').open)$('#account-edit')?.reset();
  });

  function bind(form,submit){
    form.onsubmit=async event=>{
      event.preventDefault();
      const button=form.querySelector('[type=submit]'),error=form.querySelector('.account-error');
      if(button.disabled)return;
      button.disabled=true;error.hidden=true;
      const values=Object.fromEntries(new FormData(form));
      try{
        if('repeat' in values){
          if(values.password!==values.repeat)throw new Error('两次输入的密码不一致。');
          const length=[...values.password].length;
          if(length<12||length>128)throw new Error('密码长度须为 12 至 128 个字符。');
          delete values.repeat;
        }
        await submit(values);
      }catch(e){
        error.textContent=e.message||'操作失败，请重试。';error.hidden=false;
        error.scrollIntoView({block:'nearest'});
      }finally{button.disabled=false}
    };
  }
  async function change({current,password}){
    await api('change-password',{current,password});
    channel?.postMessage('changed');
    leave('密码已修改，请用新密码登录。');
  }
  async function logout(){
    await api('logout');
    channel?.postMessage('logout');
    leave('已退出登录。');
  }
  function gate(title,description,fields,label,submit){
    const form=$('#unlock');
    form.className='account-gate';
    form.innerHTML=`<div class="wordmark"><img src="./mark.svg" alt="" width="30" height="30">GeoBrief</div>
      <h1>${esc(title)}</h1><p>${esc(description)}</p>${fields}${errorBox}
      <button type="submit" class="primary">${label} ${ico('right')}</button>`;
    $('.entryfoot').innerHTML=user?'<span>当前用户 · '+esc(user.username)+'</span>'+btn('logout','退出登录')
      :'<span>团队工作台</span><span>获取账号或重置密码请联系管理员</span>';
    bind(form,submit);
    $('#gate').hidden=false;
    form.querySelector('input:not([type=hidden])')?.focus({preventScroll:true});
  }
  async function enter(member,notice=''){
    user=member;
    if(!user)return gate('登录公众号工作台',notice||'从每日地学论文中选题，配图并编辑推文。',
      username+password('password','密码',true),'登录',async values=>{
        const result=await api('login',values);
        channel?.postMessage('login');
        await enter(result.user);
      });
    if(user.mustChange)return gate('设置新密码',user.username+'，首次登录或重置密码后，请先修改密码。',changeFields(),'修改密码并重新登录',change);
    $('#unlock').replaceChildren();
    $('#unlock').onsubmit=null;
    $('.entryfoot').replaceChildren();
    try{await open(user)}
    catch(e){gate('暂时无法读取论文库',e.message,'','重试',()=>enter(user))}
  }
  async function start(){
    const notice=history.state?.notice;
    if(notice)history.replaceState(null,'');
    try{await enter((await api('session')).user,notice)}
    catch(e){await enter(null,e.message)}
  }

  function profile(){
    modal('我的账号',`<div class="account-profile">
      <h3>${esc(user.username)} <span class="role-tag">${roles[user.role]}</span></h3>
      <p>${rights[user.role]}</p>
      <small>本次登录 · ${esc(time(user.lastLogin))}</small></div>
      <div class="account-menu">${user.role==='admin'?btn('users','用户管理','users'):''}
      ${btn('settings','工作台设置','gear')}${btn('password','修改密码','key')}${btn('logout','退出登录','exit')}</div>`);
  }
  function editForm(title,fields,label,submit,back='users'){
    modal(title,`<form id="account-edit" class="form">${fields}${errorBox}
      <div class="account-actions">${btn(back,'取消')}<button type="submit" class="primary">${label}</button></div></form>`);
    const form=$('#account-edit');
    form.querySelector('[data-action]').type='button';
    bind(form,submit);
    form.querySelector('input:not([type=hidden]),select')?.focus();
  }
  function changePassword(){
    editForm('修改密码',changeFields()+'<small>修改后，此账号在所有设备上都需要重新登录。</small>','修改并重新登录',change,'account');
  }
  async function users(){
    members=(await api('users')).users;
    modal('用户管理',roleGuide+`<div class="user-toolbar row"><b>全部用户 · ${members.length}</b>
      <div class="spacer"></div>${btn('create-user','创建用户','plus','','primary')}</div>
      <div class="users">${members.map(m=>`<section>
        <div class="member">
          <div><b>${esc(m.username)}</b> ${user.id===m.id?'<small>（本人）</small>':''}
            <span class="role-tag">${roles[m.role]}</span>
            ${!m.active?'<small class="warn">已停用</small>':m.mustChange?'<small class="warn">待改密</small>':''}</div>
          <small>最近登录 · ${esc(time(m.lastLogin))}</small>
        </div>
        <div class="member-actions">${user.id===m.id?btn('password','修改密码'):
          btn('member-role','更改角色','',m.id)+btn('member-password','重置密码','',m.id)+
          btn('member-active',m.active?'停用':'启用','',m.id,m.active?'warn':'')}</div>
        </section>`).join('')}</div>`,'','wide');
  }
  function manage(action,id){
    if(user.role!=='admin')throw new Error('只有管理员可管理用户。');
    if(action==='users')return users();
    const member=members.find(m=>m.id===Number(id));
    const save=async values=>{
      const form=$('#account-edit');
      if(member)await api('update-user',{id:member.id,...values});
      else await api('create-user',values);
      form.reset();
      if(!form.isConnected||!$('#popup').open)return;
      await users();
      toast(member?'账号已更新':'已创建用户，请私下告知对方初始密码。');
    };
    if(action==='create-user')return editForm('创建用户',username+
      '<small>用户名可用 3 至 32 位英文字母、数字、点、短横线或下划线。</small>'+
      chooseRole('viewer')+replacement('初始密码')+'<small>用户首次登录时需修改密码。</small>','创建用户',save);
    if(!member||member.id===user.id)throw new Error('请选择其他用户。');
    const name=esc(member.username);
    if(action==='member-role')return editForm('更改角色',`<p>更改 <b>${name}</b> 的角色后，对方需要重新登录。</p>`+
      chooseRole(member.role)+roleGuide,'保存角色',save);
    if(action==='member-password')return editForm('重置密码',`<p><b>${name}</b> 将退出所有设备，下次登录时须修改临时密码。</p>`+
      replacement('临时密码'),'重置密码',save);
    if(action==='member-active'){
      const label=member.active?'停用':'启用';
      return editForm(label+'账号',`<p>确定${label} <b>${name}</b> 的账号吗？${member.active?'停用会立即撤销该用户的所有登录会话。':'该用户将可以重新登录。'}</p>`,
        '确认'+label,()=>save({active:!member.active}));
    }
  }
  return {start,leave,get user(){return user},get leaving(){return leaving},
    profile,logout,changePassword,manage};
}
