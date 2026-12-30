/* New-user walkthrough. Uses a new signed public visitor and real merchant APIs.
 * Only the synthetic exercise visitor's credentials live in this closure.
 * Never put admin or visitor-session tokens in a link, QR, log, or storage.
 */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const DEMO_QUERY = "【演练】请转人工：收货地址如何修改？（仅模拟，不填写真实地址）";
  const DEMO_REPLY = "【演练回复】您好，我们已收到咨询，问题已处理。";
  const s = {tenant:null, initialized:false, owner:false, busy:false, step:1, ready:null,
             visitor:null, session:null, conv:null, replied:false, replyId:null, replyText:null,
             closed:false, complete:false, attemptText:null, replyAttempted:false};
  const msg = text => $("onb-status").textContent = text;
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  function show(step){
    s.step=step;
    for(const pane of document.querySelectorAll("[data-onb-step]"))pane.hidden=Number(pane.dataset.onbStep)!==step;
    for(const badge of document.querySelectorAll("[data-onb-badge]")){
      const n=Number(badge.dataset.onbBadge);
      badge.classList.toggle("current",n===step&&!s.complete);
      badge.classList.toggle("done",n<step||s.complete);
      if(n===step)badge.setAttribute("aria-current","step");else badge.removeAttribute("aria-current");
    }
    controls();
  }
  function controls(){
    $("onb-save").disabled=s.busy||!s.initialized||!s.owner;
    $("onb-use-existing").disabled=s.busy||!s.initialized;
    $("onb-copy").disabled=s.busy||!s.initialized||!$("onb-link").value;
    $("onb-send-demo").disabled=s.busy||!s.initialized||!!s.conv||s.closed;
    $("onb-send-reply").disabled=s.busy||!s.conv||s.replied||s.closed;
    $("onb-to-close").disabled=s.busy||!s.replied||s.closed;
    $("onb-close-demo").disabled=s.busy||!s.replied||s.closed;
    $("onb-close-demo").hidden=s.closed;
    $("onb-abandon").hidden=!s.conv||s.closed;
    $("onb-abandon").disabled=s.busy;
    $("onb-view-history").disabled=!s.conv||s.busy;
    $("onb-reset").disabled=s.busy||!s.closed;
    $("onb-reset").hidden=!s.closed;
    for(const id of ["onb-name","onb-agent","onb-greeting"])$(id).disabled=s.busy||!s.owner;
    for(const b of document.querySelectorAll("[data-onb-next]"))b.disabled=s.busy||!s.initialized;
  }
  async function run(task){
    if(s.busy)return;
    s.busy=true;controls();
    try{await task()}
    catch(e){msg(e?.message||"操作未完成，请检查网络后重试。")}
    finally{s.busy=false;controls()}
  }
  function publicLink(){
    const preview=new URL("/chat",location.origin);
    preview.searchParams.set("key",TENANT.widget_key);
    $("onb-preview").href=preview.href;
    let link=preview;
    try{
      if(s.ready.customer_url){
        const candidate=new URL(s.ready.customer_url);
        if(candidate.pathname==="/chat"&&!candidate.username&&!candidate.password&&
           candidate.searchParams.get("key")===TENANT.widget_key&&
           [...candidate.searchParams.keys()].length===1&&
           (candidate.protocol==="https:"||["localhost","127.0.0.1","[::1]"].includes(candidate.hostname)))link=candidate;
      }
    }catch{}
    $("onb-link").value=link.href;
    const share=s.ready.public_https_configured&&link.protocol==="https:"&&link.href===s.ready.customer_url;
    $("onb-share-note").textContent=share ?
      "已配置 HTTPS 客户域名；尚未验证公网是否可访问。请先用另一台设备试开链接，再正式发给客户。" :
      "目前只有本机/局域网演练入口。不要在开放网络分享 HTTP 链接或真实数据；正式使用须由部署人员配置 HTTPS 公网域名（PUBLIC_BASE_URL）。";
    $("onb-copy").textContent=share?"复制客户链接":"复制演练链接";
    const qr=s.ready.customer_qr;
    const validQr=link.href===s.ready.customer_url && typeof qr==="string" && /^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(qr);
    $("onb-qr-card").hidden=!validQr;
    if(validQr){
      $("onb-qr").src=qr;
      $("onb-qr-note").textContent=share?"扫描客户入口（须在另一设备验证可达性）。":"此二维码仅指向本机演练地址；其他设备不能通过 localhost 访问。";
    }else $("onb-qr").removeAttribute("src");
  }
  function refreshReadiness(){
    $("onb-readiness").textContent=(s.ready.ai_configured?
      "AI：已配置密钥，服务可用性与答复质量仍需单独验证。":
      "AI：未配置模型密钥；知识库规则与人工客服仍可使用。")+
      " 外部渠道：本向导只验收网页客服；WhatsApp/Ozon 等需官方授权和独立验证。"+
      (location.protocol==="https:"?" 当前后台使用 HTTPS。":" 当前后台为 HTTP，仅建议隔离环境演练；不要传入真实数据。");
  }
  window.onboardingInit = async function(){
    if(!TENANT||!TENANT.widget_key){msg("正在读取店铺，请稍等。");return}
    if(s.initialized&&s.tenant===TENANT.id){controls();return}
    await run(async()=>{
      s.ready=await api("/api/onboarding/status");
      s.tenant=TENANT.id;s.owner=!!s.ready.owner;s.initialized=true;
      $("onb-name").value=TENANT.name||"";
      $("onb-agent").value=TENANT.agent_name||"在线客服";
      $("onb-greeting").value=TENANT.greeting||"您好！有什么可以帮您？";
      publicLink();refreshReadiness();show(1);
      msg(s.owner?"先确认店铺显示内容，再继续。":"当前是客服坐席，不能修改店铺名称；使用现有设置即可继续演练。");
    });
  };
  $("onb-save").onclick=()=>run(async()=>{
    const values={name:$("onb-name").value.trim(),agent_name:$("onb-agent").value.trim(),greeting:$("onb-greeting").value.trim()};
    if(!s.owner||Object.values(values).some(v=>!v))throw Error("请填写店铺名称、客服名称和欢迎语。");
    await api("/api/settings",{method:"POST",body:values});
    Object.assign(TENANT,values);
    $("shopName").textContent=values.name;
    $("setName").value=values.name;$("cfgAgentName").value=values.agent_name;$("setGreeting").value=values.greeting;
    if(typeof syncPreview==="function")syncPreview();
    show(2);msg("设置已保存，客户页面将使用新的欢迎语。");
  });
  $("onb-use-existing").onclick=()=>{show(2);msg("已保留现有店铺设置。")};
  $("onb-copy").onclick=async()=>{
    try{await navigator.clipboard.writeText($("onb-link").value);msg("链接已复制；正式分享前请确认 HTTPS 和另一台设备可打开。")}
    catch{$("onb-link").focus();$("onb-link").select();msg("此浏览器不允许自动复制，请手动复制选中的链接。")}
  };
  for(const b of document.querySelectorAll("[data-onb-next]"))b.onclick=()=>{if(!s.busy){show(Number(b.dataset.onbNext));msg("");}};
  async function publicRequest(path,body,session){
    const headers={};
    const options={cache:"no-store",credentials:"omit",redirect:"error",headers};
    if(body){headers["Content-Type"]="application/json";options.method="POST";options.body=JSON.stringify(body)}
    if(session)headers["X-Widget-Session"]=session;
    const ctl=new AbortController();options.signal=ctl.signal;
    const timeout=setTimeout(()=>ctl.abort(),15000);
    try{
      const r=await fetch(path,options);
      if(!r.ok)throw Error(r.status===429?"演练额度或频率已达上限，请稍后再试。":"演练接口未成功，请检查网络后重试（"+r.status+"）。");
      return await r.json();
    }catch(e){if(e.name==="AbortError"||e instanceof TypeError)throw Error("网络中断或超时，尚未核验成功。");throw e;}
    finally{clearTimeout(timeout)}
  }
  function poll(){
    if(!s.visitor||!s.session)throw Error("演练访客凭证已清除，无法继续，请重新开始。");
    const q=new URLSearchParams({key:TENANT.widget_key,visitor_id:s.visitor,since:"0"});
    return publicRequest("/api/widget/poll?"+q.toString(),null,s.session);
  }
  async function findDemo(){
    if(!s.visitor)return false;
    const convs=await api("/api/conversations");
    const found=convs.find(c=>c.visitor_id===s.visitor&&c.channel==="widget");
    if(!found)return false;
    const messages=await api("/api/conversations/"+found.id+"/messages");
    const exact=messages.find(m=>m.role==="user"&&m.content===DEMO_QUERY);
    if(!exact)return false;
    s.conv=found.id;
    $("onb-inbox").hidden=false;$("onb-incoming").textContent=exact.content;
    $("onb-received-state").textContent=found.status==="human"?"真实后台已检索到本次演练，已进入人工客服。":"真实后台已检索到本次演练，可发送人工回复。";
    return true;
  }
  $("onb-send-demo").onclick=()=>run(async()=>{
    if(s.conv)return;
    msg("正在创建隔离演练访客并发送虚构咨询…");
    if(!s.visitor){
      const result=await publicRequest("/api/widget/session",{key:TENANT.widget_key});
      if(!/^v_[0-9a-f]{32}$/.test(result.visitor_id||"")||typeof result.session_token!=="string")throw Error("演练访客创建失败。");
      s.visitor=result.visitor_id;s.session=result.session_token;
    }
    // If a previous network request was ambiguous, recover only the same exercise.
    if(!await findDemo()){
      const r=await publicRequest("/api/widget/chat",{key:TENANT.widget_key,visitor_id:s.visitor,session_token:s.session,channel:"widget",message:DEMO_QUERY});
      if(!Number.isInteger(r.conversation_id))throw Error("后台未返回演练会话，请重试核验。");
      if(!await findDemo())throw Error("访客消息已提交，但后台尚未查到。请再次点击核验，不会主动创建其他访客。");
      if(s.conv!==r.conversation_id)throw Error("演练会话不匹配，请勿继续回复。");
    }
    msg("已核实真实后台收到本次演练。现在请发送人工回复。");
  });
  async function verifyReply(expectedId,content){
    // Retry a bounded number of times; no claim of receipt without exact matching payload.
    for(let i=0;i<3;i++){
      const result=await poll();
      const match=(result.messages||[]).find(m=>m.content===content&&(!expectedId||m.id===expectedId));
      if(match)return match;
      if(i<2)await sleep(350);
    }
    return null;
  }
  $("onb-send-reply").onclick=()=>run(async()=>{
    if(!s.conv||s.replied||s.closed)return;
    const content=$("onb-reply").value.trim();
    if(!content)throw Error("请输入演练回复。");
    if(s.attemptText&&s.attemptText!==content)throw Error("上次回复尚未核验，请保持原内容重试，避免重复发送。");
    s.attemptText=content;
    msg("正在通过真实坐席接口回复，并查询演练访客收件箱…");
    let match=await verifyReply(s.replyId,content);
    if(!match&&!s.replyAttempted){
      s.replyAttempted=true;
      const response=await api("/api/conversations/"+s.conv+"/reply",{method:"POST",body:{content}});
      if(!Number.isInteger(response.id))throw Error("回复提交状态未核验，请保持原文重试。");
      s.replyId=response.id;
      match=await verifyReply(s.replyId,content);
    }
    if(!match)throw Error("回复发送状态尚未核验。请保持原文再次查询；不会自动重复发送。若始终无法确认，可以提前结束本次演练。");
    s.replied=true;s.replyId=match.id;s.replyText=match.content;
    $("onb-visitor-ack").hidden=false;$("onb-visitor-ack").textContent="✓ 演练访客已收到人工回复："+match.content;
    $("onb-reply").disabled=true;
    msg("访客收件箱已核验，可进入结束会话。");
  });
  $("onb-to-close").onclick=()=>{if(s.replied){show(4);msg("最后一步：实际结束会话并核验访客端状态。")}};
  function forgetVisitor(){s.visitor=null;s.session=null}
  async function finish(early){
    if(!s.conv)throw Error("尚无演练会话。");
    msg("正在结束本次演练并查询访客端状态…");
    const r=await api("/api/conversations/"+s.conv+"/close",{method:"POST"});
    if(r.status!=="closed")throw Error("后台尚未确认会话结束。");
    const visitor=await poll();
    if(visitor.status!=="closed")throw Error("访客端尚未确认会话结束，请重新核验。");
    s.closed=true;s.complete=!early&&s.replied;
    forgetVisitor();show(4);
    $("onb-complete").hidden=!s.complete;
    if(early){
      // Never show a completed badge if the reply receipt was not verified.
      $("onb-complete").hidden=true;
      $("onb-close-demo").hidden=true;
      msg("已提前结束演练并清除本页演练凭证；未核验全部流程，不记为闭环通过。可重新开始演练。");
    }else msg("人工网页客服的消息、回复、收件和结案均已核实；演练凭证已清除。");
  }
  $("onb-close-demo").onclick=()=>run(()=>finish(false));
  $("onb-abandon").onclick=()=>{if(confirm("提前结束本次演练？这不会把尚未核验的步骤算作完成。"))run(()=>finish(true))};
  $("onb-view-history").onclick=()=>{if(s.conv){go("conversations");openConv(s.conv).catch(e=>toast(e.message))}};
  $("onb-reset").onclick=()=>{
    if(!s.closed)return;
    forgetVisitor();s.conv=null;s.replied=false;s.replyId=null;s.replyText=null;s.attemptText=null;s.replyAttempted=false;s.closed=false;s.complete=false;
    $("onb-inbox").hidden=true;$("onb-visitor-ack").hidden=true;$("onb-visitor-ack").textContent="";
    $("onb-incoming").textContent="";$("onb-received-state").textContent="";
    $("onb-reply").disabled=false;$("onb-reply").value=DEMO_REPLY;$("onb-complete").hidden=true;
    show(3);msg("已准备新的独立演练访客。");
  };
  // Never keep visitor/session credentials in browser storage, even on workflow navigation.
  addEventListener("pagehide",forgetVisitor);
  controls();
})();
