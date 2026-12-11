let channels = [];
const $ = id => document.getElementById(id);
async function request(path, body) {
  const result = await fetch(path, body ? {method:'POST', headers:{'Content-Type':'application/json','X-RESTREEM':'1'},body:JSON.stringify(body)} : {});
  if(result.status===401){location.replace('/login');throw Error('Sessão encerrada.');}
  const data = await result.json();
  if (!result.ok) throw Error(data.error || 'Falha na solicitação');
  return data;
}
function draw() {
  $('total').textContent = channels.length;
  $('active').textContent = channels.filter(c=>c.status==='ao vivo').length;
  $('viewers').textContent = channels.reduce((n,c)=>n+c.viewers,0);
  $('channels').replaceChildren();
  const rows = channels.filter(c=>(c.title+' '+c.genre).toLocaleLowerCase().includes($('search').value.toLocaleLowerCase()));
  if (!rows.length) { const p=document.createElement('p');p.className='empty';p.textContent=channels.length?'Nenhum canal encontrado.':'Sincronize a lista IPTV para importar somente os canais de TV.';$('channels').append(p); }
  for (const c of rows) {
    const row=document.createElement('article');row.className='channel';
    const info=document.createElement('div');const title=document.createElement('h3');title.textContent=c.title;
    const meta=document.createElement('p');meta.textContent=(c.genre||'TV')+' · '+c.status+' · '+c.viewers+' sessões · '+c.retries+' reconexões';
    if(c.last_error) meta.textContent+=' · '+c.last_error;
    if(c.using_fallback) meta.textContent+=' · origem alternativa';
    if(c.last_segment_at) meta.textContent+=' · último sinal '+new Date(c.last_segment_at*1000).toLocaleTimeString('pt-BR');
    if(c.capture_mode==='browser') meta.textContent+=' · player original · '+c.player_recoveries+' recuperações do player';
    if(c.capture_mode==='relay') meta.textContent+=' · relay direto · reserva '+c.buffer_seconds+'s · '+c.gaps+' lacunas na origem';
    info.append(title,meta);
    const actions=document.createElement('div');actions.className='actions';
    const copy=document.createElement('button');copy.textContent='Copiar link CDN';copy.className='secondary';
    copy.title='Link direto terminado em .m3u8. Na CDN, escolha Pulled HLS.';
    copy.onclick=async()=>{try{await navigator.clipboard.writeText(c.url);$('message').textContent=c.status==='ao vivo'?'Link CDN copiado. Na CDN, selecione Pulled HLS.':'Link copiado. Estado atual: '+c.status+'. O endereço permanece o mesmo quando o sinal voltar.';}catch{$('message').textContent=c.url;}};
    const toggle=document.createElement('button');toggle.textContent=c.enabled?'Parar':'Transmitir';
    toggle.onclick=async()=>{toggle.disabled=true;try{await request(c.enabled?'/api/stop':'/api/start',{key:c.key});$('message').textContent=c.enabled?'Canal parado. O link não transmite enquanto estiver parado.':'Iniciando transmissão. Aguarde o estado ao vivo para copiar o M3U8.';await refresh();}catch(e){$('message').textContent=e.message;}finally{toggle.disabled=false;}};
    const watch=document.createElement('button');watch.textContent='Assistir';watch.className='secondary';
    watch.onclick=()=>window.open('/watch/'+c.key,'_blank','noopener');
    actions.append(watch,copy,toggle);row.append(info,actions);$('channels').append(row);
  }
}
async function refresh(){try{channels=(await request('/api/status')).channels;draw();}catch(e){$('message').textContent='Não foi possível atualizar o estado: '+e.message;}}
$('search').oninput=draw;
$('sync').onclick=async()=>{ $('sync').disabled=true;$('message').textContent='Importando somente canais de TV…';try{await request('/api/sync',{});await refresh();$('message').textContent='Catálogo atualizado.';}catch(e){$('message').textContent=e.message;}finally{$('sync').disabled=false;}};
async function poll(){await refresh();setTimeout(poll,5000);}poll();

document.getElementById('logout').onclick=async()=>{await request('/api/logout',{});location.replace('/login');};

$('add-channel-form').onsubmit=async event=>{
  event.preventDefault();
  const button=$('add-submit');button.disabled=true;button.textContent='Cadastrando…';
  $('add-message').textContent='Salvando canal e gerando link…';$('add-message').classList.remove('error');
  $('add-result').hidden=true;
  try{
    const result=await request('/api/channels',{
      title:$('channel-title').value.trim(),genre:$('channel-genre').value.trim(),
      source_url:$('channel-source').value.trim(),start:$('channel-start').checked
    });
    $('added-url').value=result.url;$('add-result').hidden=false;
    $('add-message').textContent=result.message;
    $('search').value=$('channel-title').value.trim();
    $('add-channel-form').reset();await refresh();
  }catch(e){$('add-message').textContent=e.message;$('add-message').classList.add('error');}
  finally{button.disabled=false;button.textContent='Adicionar e gerar link';}
};
$('copy-added').onclick=async()=>{
  try{await navigator.clipboard.writeText($('added-url').value);$('add-message').textContent='Link copiado. Na CDN, selecione Pulled HLS.';}
  catch{$('added-url').focus();$('added-url').select();$('add-message').textContent='Selecione e copie o link exibido abaixo.';}
};
