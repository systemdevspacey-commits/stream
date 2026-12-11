# RESTREEM — relay HLS direto

## Implementação atual

O serviço usa `relay.py` e `hls.py`. A captura por navegador e a recodificação foram retiradas do caminho de produção. Somente canais ativados no painel mantêm ingestão. Os mesmos links públicos foram preservados.

Cada canal consulta a playlist independentemente dos downloads, baixa até seis segmentos em paralelo, publica somente segmentos completos e na ordem correta e compartilha os arquivos locais com os espectadores. O conteúdo original é preservado byte a byte. A playlist mantém uma janela de aproximadamente 60 segundos, com início sugerido 20 segundos atrás do fim; players podem ignorar essa sugestão. Essa reserva acrescenta atraso à transmissão.

Renovações de URL são solicitadas após erros ou falta de avanço. A sequência pública permanece crescente após reinício da origem, inclusive quando o endereço permanece igual, e mudanças são sinalizadas por descontinuidade. O cache é isolado por execução e reinício da origem para impedir a reutilização de vídeo antigo quando a origem recicla URLs. Downloads ainda na fila da geração anterior são cancelados. Falhas de playlist e segmentos e reinícios da origem ficam no diagnóstico do canal, sem URLs ou credenciais. Lacunas irrecuperáveis são contabilizadas, não ocultadas. Segmentos antigos permanecem disponíveis por pelo menos três minutos, salvo reinicialização administrativa ou indisponibilidade de disco.

O painel mostra estado, reserva local, total de segmentos e lacunas da origem. A audiência continua estimada por sessões que solicitaram segmentos nos últimos 30 segundos.

## Operação

URL: https://reestrem.vext.lat

Serviço: `systemctl status restreem`. Configuração privada em `.env`; usuário e senha do painel em `ADMIN_USER` e `ADMIN_PASSWORD`. Credenciais da lista IPTV ficam somente no servidor. `SOURCE_PROVIDER=xtream` seleciona a origem ocvtab.info. `MAX_CHANNELS=3` limita canais habilitados; `BUFFER_SECONDS` define a reserva inicial (padrão 20). O motor ativo é sempre relay direto.

O serviço nativo usa Python. Nos canais com `cdn_pack_seconds`, como a Gazeta Vitória, o FFmpeg reempacota os segmentos. Se o processo exceder 15 segundos, o relay publica os segmentos originais já baixados, usa a entrega direta por 60 segundos e volta a tentar o empacotamento. A playlist sinaliza as duas transições com `#EXT-X-DISCONTINUITY`. `docker compose up -d --build` usa o mesmo motor, com Caddy para HTTPS.

A cada 15 segundos o serviço verifica os canais habilitados. Quando uma captura termina em `erro no relay` e suas threads já encerraram, o serviço reinicia apenas aquela captura e registra `relay-restart` no diagnóstico. Durante a preparação do novo buffer, o link pode servir a última playlist publicada por até 35 segundos após a publicação.

## Formatos e limites

Suporta playlists de mídia HLS, seleção de variante com áudio multiplexado, MPEG-TS, mapas fMP4 e AES-128 padrão HLS. Não suporta DRM, playlists com áudio separado nem byte ranges; esses formatos geram erro explícito. A proteção de acesso da origem é respeitada.

Os endpoints internos da WorkTV podem mudar. O relay não corrige uma origem que devolve HTTP 502/503 ou entrega mídia insuficiente. Uma reserva finita não garante continuidade ilimitada durante falhas da origem. A capacidade total depende de banda, disco e quantidade de espectadores.

## Verificação

`python3 -m unittest discover -s tests -v`

Testes incluem ordem de chegada invertida, retenção de playlist até completar a reserva, preservação dos bytes, sequência crescente após troca da origem, IV AES-128 baseado na sequência original, autenticação e entrega pública. Os módulos anteriores permanecem no diretório para referência, mas não são importados pelo servidor.

## Verificação da correção do Gazeta — 28/11/2026

19 testes automatizados passaram. A versão em execução estava anterior à correção de reinício da origem no mesmo endereço; o serviço foi reiniciado para carregá-la junto com o isolamento de cache por geração e os diagnósticos. O Rural retomou a transmissão.

Na observação após a reinicialização, o Gazeta apresentou uma lacuna inicial e continuou recebendo segmentos sem novas lacunas ou erros de download durante vários minutos. A decodificação local de 90 segundos terminou com código 0, sem mensagens de erro, em 130,4 segundos. O teste público com decodificação ficou abaixo do tempo real e atingiu o limite de duração da validação; houve segmentos expirados e avisos de timestamps. A carga de CPU durante a decodificação limita essa medição. Não houve validação visual no navegador do usuário.

O teste público sem decodificação (`-c copy`) completou 90 segundos de mídia em 91,8 segundos de observação, código 0 e nenhum aviso. Ao final, ambos os canais estavam ao vivo; o Gazeta permanecia sem erros de download e sem novas lacunas além da lacuna inicial. Esse teste verifica entrega e continuidade de pacotes, não substitui a reprodução visual no navegador.

## Player com recuperação automática

O botão **Assistir** abre `/watch/<chave-do-canal>`. Esse endereço usa HLS.js 1.6.13 servido localmente (licença MIT em `static/vendor/hls-LICENSE.txt`) e tenta reconectar após erros fatais ou 15 segundos sem avanço. Enquanto a origem está indisponível, mostra o estado e repete a tentativa, com intervalo limitado a 15 segundos. Pausas voluntárias são preservadas. A reprodução começa sem som para permitir autoplay; o som pode ser ativado nos controles.

O M3U8 permanece disponível para aplicativos externos, mas a recuperação do novo player só se aplica ao endereço `/watch/`. A página não consegue gerar vídeo durante falhas HTTP 502/503 da origem. `tests/watch_recovery_check.py` é uma validação opt-in em Chromium com mídia sintética e uma interrupção de 45 segundos; não interrompe canais reais.

Validação em 29/11/2026: 20 testes automatizados passaram. O teste opt-in em Chromium reproduziu mais de 58 segundos de mídia, recuperou automaticamente após uma indisponibilidade simulada de 45 segundos e preservou a pausa manual. O primeiro teste com áudio sintético ficou abaixo do tempo real neste ambiente; o teste de recuperação usa vídeo sintético sem áudio. Esse resultado comprova a reconexão do player, não a estabilidade da fonte externa do Gazeta.

Após a publicação, a página `/watch/` respondeu HTTP 200 e o navegador executou nove tentativas automáticas sem erros JavaScript durante a observação. A origem real do Gazeta continuou retornando HTTP 503: nenhum segmento foi recebido nessa janela, portanto não foi possível validar a reprodução real após a publicação. O Rural estava ao vivo, com 32 segmentos e nenhum erro ou lacuna desde o reinício. A instabilidade da origem do Gazeta permanece pendente; o novo player resolve a retomada do cliente, não a indisponibilidade do fornecedor.

## Integração IPTV preparada — 30/11/2026

`xtream_provider.py` consulta somente `get_live_categories` e `get_live_streams`, exige stream_type live e exclui rádios e categorias adultas. Não solicita catálogos de filmes ou séries. Preserva o domínio HTTP/TLS ao usar um upstream confirmado e limita a três requisições simultâneas e três canais ativos. As credenciais são lidas das variáveis IPTV_USERNAME/IPTV_PASSWORD; não são incluídas no catálogo público. Seleção por SOURCE_PROVIDER=xtream, conforme .env.example.

24 testes passaram. Integração não ativada: a URL get.php fornecida em devspacey.com respondeu HTTP 200 com 235 bytes de HTML Welcome to nginx, em vez de M3U. A API também não retornou JSON. É necessário corrigir a origem do domínio junto ao fornecedor ou obter um endereço funcional antes da sincronização. Nenhum canal da nova conta foi importado e o serviço anterior foi mantido. Testes com credenciais nos IPs alternativos foram bloqueados pela revisão automática; a checagem posterior sem credenciais recebeu HTTP 403.

## Nova origem validada — ocvtab.info

A API autenticou a conta e retornou 2.256 canais de TV em 41 categorias, após excluir itens que não são live, rádios e adultos. Nenhum catálogo de VOD ou séries é solicitado pelo importador. A conta permite três conexões. Os links e a seleção de Rural FHD e Gazeta Vitória FHD foram preservados no plano privado de migração; os demais canais ficam disponíveis no catálogo e inicialmente desativados.

A URL de reprodução observada na M3U usa /usuario/senha/id.m3u8. O fornecedor redireciona para servidores de mídia; agora o relay resolve segmentos relativos contra a URL final da playlist. 25 testes passaram, incluindo esse redirecionamento. A playlist real do Gazeta respondeu HTTP 200. A operação de todos os canais e sua validação conjunta ficaram pendentes de autorização abrangente para os redirecionamentos do fornecedor após rejeição da revisão automática; a migração não foi aplicada nessa etapa.

## Migração aplicada — 30/11/2026

Após autorização explícita para os redirecionamentos do fornecedor, foram importados 2.256 canais de TV em 41 categorias pela API de ocvtab.info. Filmes e séries sob demanda não foram importados; canais lineares 24h permanecem incluídos. Somente Canal Rural FHD e Globo TV Gazeta Vitoria FHD ficaram ativos, com os mesmos links públicos anteriores. Limite de três canais e três requisições simultâneas na origem. Credenciais no arquivo privado .env e backup pré-migração em .migration-backups. O serviço está usando Xtream, não WorkTV.

Playlists e segmentos reais dos dois canais foram validados antes da troca. 25 testes de regressão passaram.

Validação pós-migração: API do painel confirmou 2.256 canais Xtream e dois ativos. O teste público do Gazeta (`-c copy`) completou 90 segundos de mídia em 92,5 segundos de observação, código 0 e nenhum aviso. Chromium mostrou quadros avançando, nenhuma recuperação e nenhum erro JavaScript durante a amostra. Ao final, Gazeta e Rural tinham 29 segmentos cada, zero tentativas por erro e zero lacunas. Observação curta; não comprova estabilidade de todos os canais ou ausência de futuras falhas do fornecedor.

## Login e ingestão CDN

O painel redireciona visitantes não autenticados para `/login`, com formulário responsivo. Credenciais ADMIN_USER/ADMIN_PASSWORD preservadas. Sessões opacas em memória duram 12 horas e usam cookie Secure, HttpOnly e SameSite=Strict; logout invalida a sessão. Reiniciar o serviço encerra as sessões. Basic Auth continua aceito para integração administrativa existente, sem solicitar autenticação nativa ao navegador. POST exige X-RESTREEM, inclusive login/logout.

O botão **Copiar link CDN** fornece `/live/<chave>/index.m3u8`. A playlist responde HTTP 200 diretamente, sem redirecionar para sid. Segmentos mantêm sid para audiência estimada; clientes sem sid são agrupados por IP/UA com identificador HMAC. Na CDN selecionar Pulled HLS; o canal deve estar ativo. `/watch/` continua sendo somente a página para assistir.

27 testes passaram. Verificação em Chromium no endereço público confirmou erro de senha, login, catálogo com 2.256 canais, logout e ausência de erros JavaScript. Layouts desktop e móvel inspecionados; sem overflow horizontal móvel. Link CDN validado sem seguir redirecionamento: HTTP 200, Content-Type application/vnd.apple.mpegurl e corpo EXTМ3U.

## Fontes complementares TV Online

Adicionados 24 endereços distintos dos 25 resultados da página de busca Record enviada pelo usuário. Uma duplicata exata foi removida. Catálogo total: 2.280 entradas. Fontes privadas em data/public-tv.json, com apenas nome/categoria/identificador no painel. Sincronização preserva ambos os catálogos. O provedor público tem cliente HTTP independente e não recebe credenciais da assinatura.

TV Vitória (Record ES) foi ativada pela fonte JMV indicada no link, preservando Band News, Rural e Gazeta que já estavam ativos. O limite de três canais da assinatura continua aplicado; fontes públicas têm limite separado MAX_PUBLIC_CHANNELS (padrão 2). Algumas fontes da página retornaram 400/403/404 ou erro de conexão e permanecem inativas no catálogo; a importação não garante disponibilidade de todas. 30 testes passaram, incluindo preservação dos catálogos, isolamento de credenciais e limites por origem.

Validação inicial das 24 fontes: 15 playlists aceitas e 9 erros. TV Vitória retornou playlist válida e segmento de 848.632 bytes. O relay entrou ao vivo; a consulta à origem chegou a levar 13,6 segundos e houve lacunas iniciais. Link CDN: https://reestrem.vext.lat/live/787358bed7cde8136f6033df24c2478e/index.m3u8.

### Correção da captura JMV

A primeira validação pública terminou cedo, com apenas 18 segundos de mídia; código 0 não comprovava 90 segundos. Investigação confirmou timeout IPv6 (6,37 s no teste limitado) para cdn.live.br1.jmvstream.com, enquanto IPv4 conectou em 0,22 s. O cliente público agora prefere exclusivamente IPv4 nesse hostname, mantendo DNS normal, Host e validação TLS; outros hosts permanecem inalterados. Playlists medidas em 0,63–0,85 s após o ajuste, contra 13,6 s antes. 31 testes passaram, incluindo escopo de transporte e verificação TLS. Serviço reiniciado para aplicar a correção.

Validação após ajuste IPv4: entrega pública completou 89,99 segundos de mídia em 92,1 segundos, código 0. Houve oito linhas de aviso do FFmpeg (reconexão TLS e pacote de áudio/PES inconsistente); portanto não se afirma reprodução perfeita. A captura da TV Vitória terminou com 63 segmentos, zero erros de download e zero lacunas. Chromium confirmou quadros avançando, sem recuperação e sem erros JavaScript na amostra. Band News, Rural e Gazeta estavam ao vivo, também sem erros ou lacunas após o reinício. Link CDN permanece o mesmo.

## Saída CDN da TV Vitória

Após novo relato de travamentos, os contadores de captura da TV Vitória estavam sem lacunas/erros. Inspeção de segmentos mostrou H.264/AAC mais uma faixa timed_id3, com duração de cerca de dois segundos. Implementado empacotamento específico por canal (`cdn_pack_seconds=6`), sem recodificar: agrupa segmentos locais completos e usa FFmpeg com copyts/copy para gerar MPEG-TS só com vídeo e áudio, preservando tempos. Descontinuidades interrompem o agrupamento para não misturar épocas. Reserva inicial mínima de 30 segundos e janela de 90 segundos nesse modo. Demais canais continuam com relay direto; URL da TV Vitória mantida.

Validação pré-publicação com três grupos reais confirmou segmentos de 6,006 segundos, H.264/AAC e timestamps contínuos. 33 testes passaram. O empacotamento visa compatibilidade e redução de requisições da CDN, mas ainda não demonstra a causa do travamento observado na CDN externa. Requer FFmpeg instalado no servidor.

Na validação do novo empacotamento, 179,989 segundos foram entregues em 171 segundos (inclui reserva inicial), sem lacunas de captura; usuário confirmou melhora após reiniciar a ingestão na CDN. O teste identificou avisos de contadores MPEG-TS reiniciados entre arquivos. Adicionado mpegts_flags=initial_discontinuity para sinalizar esses reinícios corretamente sem alterar os timestamps. Teste com nove arquivos reais concatenados terminou sem avisos; teste automatizado com mídia sintética também verifica ausência de corrupção na junção. Ajuste final publicado, mantendo o mesmo endereço.

Validação final com sinalização TS corrigida: 89,996 segundos de mídia entregues em 127,4 segundos, código 0; 11 linhas de aviso de transporte registradas. Houve demora/reconexão na entrega pública, portanto não se afirma ausência completa de travamentos. A captura TV Vitória teve 28 grupos e zero lacunas/erros nesse intervalo. Usuário confirmou melhora na CDN após a mudança inicial.

## Gazeta: troca de FHD por HD

Após novo relato de quedas, os diagnósticos da origem FHD mostraram HTTP 404 repetidos e reinícios de sequência. A conta estava em 3/3 conexões. Apenas Gazeta foi pausado para testar HD e SD sequencialmente, reativado ao final. HD (xtream-live-131154) retornou quatro playlists e segmentos válidos, sequências 1/3/5/7, em 3,45–5,19 segundos por amostra. SD retornou 404 nas quatro consultas.

Gazeta HD substituiu FHD no mesmo link público anteriormente usado pela CDN. Chaves públicas de HD/FHD foram trocadas no catálogo, HD ativado e FHD desativado. Isso mantém a associação correta nome/id nas sincronizações. Backup privado pré-troca em .migration-backups. Os demais canais mantiveram configurações; houve um reinício compartilhado para carregar o catálogo. Não é transcodificação: usa a variante HD disponibilizada pelo fornecedor.

Usuário confirmou que HD deixou de cair, mas ainda travava. A primeira validação pública de 180 s entregou só 178 s, com avisos TLS e continuidade; não foi considerada aprovação. Comparação posterior de 90 s: loopback 89,984 s em 82 s sem avisos; HTTPS padrão 89,997 s em 85 s sem avisos; HTTPS sem persistência completou 89,997 s em 85 s, mas sofreu reset TLS e avisos de pacote. Desativar persistência não eliminou o problema. Nove trechos locais concatenados não apresentaram avisos, portanto não foi comprovada corrupção na origem nessa amostra.

Aplicado `cdn_pack_seconds=6` também à Gazeta HD, mantendo o mesmo link. Com segmentos de origem de 5 s, gera grupos de aproximadamente 10 s, áudio/vídeo sem recodificação, reserva inicial de 30 s e janela de 90 s. Quatro grupos reais foram concatenados e analisados sem avisos antes da aplicação. A configuração busca aumentar a tolerância a atrasos da entrega, acrescentando latência ao vivo; a causa da interrupção TLS não foi estabelecida. Backup privado pré-mudança em .migration-backups/gazeta-pack-*. Houve reinício compartilhado para carregar a configuração; demais configurações foram preservadas.

Validação após empacotamento da Gazeta: 179,994 s de mídia entregues em 171,5 s, código 0, zero lacunas/erros de captura e sem avisos de pacote corrompido. Houve um timeout TLS recuperado (três linhas de aviso); isso não comprova ausência futura de falhas de rede. Usuário reiniciou a ingestão e confirmou: “Ficou fluido”. Configuração mantida, mesmo link CDN.

Diagnóstico HTTPS adicional observou Cloudflare HTTP 403 / código 1010 para uma requisição Python; FFmpeg conseguiu completar a entrega. Uma rota HTTP direta por IP, limitada à Gazeta, foi testada (HLS 200; painel/API/outros canais 404), mas não adotada: removida do nginx e do workspace após confirmação do usuário. Nginx validado e recarregado. O bloqueio observado não foi estabelecido como causa das travadas na CDN.

## Cadastro manual de canais no painel

Área “Adicionar canal”: nome, categoria opcional, URL HLS HTTP/HTTPS e opção de iniciar ao cadastrar. `POST /api/channels` exige sessão/Basic de administrador e cabeçalho anti-CSRF. O link CDN gerado é estável, termina em `/index.m3u8` e usa o relay existente; a disponibilidade depende de uma origem HLS compatível. Não aceita página de player, lista IPTV, RTMP ou MPEG-TS bruto como entrada deste formulário.

Origens ficam exclusivamente em `data/public-tv.json` (0600), sem exposição no catálogo, resposta de cadastro ou links da CDN. Canais manuais usam identificadores `public-tv-custom-*` e o provedor independente da assinatura. Duplicatas exatas e URLs inválidas são rejeitadas. Ao atingir MAX_PUBLIC_CHANNELS, o cadastro é salvo parado com link e mensagem explicativa. A sincronização incorpora as fontes manuais sob o mesmo lock da gravação, inclusive se forem cadastradas enquanto a lista principal carrega, preservando chaves e estado.

Validação: 40 testes passaram, incluindo autenticação, CSRF, origem privada, persistência, sincronização, limite, duplicatas e rollback de erro de escrita. Teste isolado de navegador cadastrou um canal HLS sintético, recebeu playlist/segmento 200 e decodificou três segundos com FFmpeg sem erros; sincronização preservou o canal e link. Layout verificado em desktop e celular (390 px), sem overflow horizontal ou erros JavaScript. Nenhum canal de teste foi cadastrado em produção. Serviço reiniciado para publicação.

## Recuperação da Gazeta após perda de sinal

Novo relato de “Aguardando sinal”: origem HD apresentou HTTP 404 e falhas de download, enquanto a publicação ficou sem trechos novos. Amostra isolada (Gazeta pausada, seis consultas sequenciais sem exceder o limite da assinatura) conseguiu baixar todos os trechos; um trecho de 5 s levou 7,01 s, os demais 1,30–3,10 s, playlists 0,64–1,83 s. Não é garantia de disponibilidade permanente do fornecedor.

Revisão encontrou espera sem prazo e sem ordem garantida no semáforo compartilhado, até 12 trabalhos agendados por canal e espera de 30–36 s por trecho mesmo já ausente na janela da origem. Substituído por admissão FIFO limitada a três requisições simultâneas, prazo de fila de 20 s, dois downloads por canal Xtream e sem fila adicional no executor. Xtream começa nos três trechos mais recentes ao iniciar ou reiniciar a sequência. Polling usa metade da duração-alvo (máximo 3 s). Se um trecho saiu da janela e há outro completo adiante, a retomada sinaliza descontinuidade após duas durações-alvo (mínimo 6 s); trechos ainda anunciados mantêm a tolerância anterior. Encerramento cancela trabalhos pendentes e downloads ainda não iniciados verificam o sinal de parada.

44 testes passaram, incluindo ordem FIFO, retirada de requisição expirada da fila, retomada de trecho vencido sem antecipar a desistência de trecho ainda anunciado e início próximo do ao vivo. Serviço reiniciado. Mantidos Gazeta HD, empacotamento, buffer e link público. Essas mudanças corrigem espera/recuperação local; não eliminam indisponibilidade da origem.

A validação subsequente não completou três minutos: a origem voltou a responder 404/reiniciou a sequência, e o consumidor encerrou após 99,990 s. Portanto a melhoria da fila não comprovou estabilidade da origem. FHD retornou 404 em duas tentativas; SD falhou uma vez e depois entregou um segmento. Entrada MPEG-TS (.ts) do mesmo canal retornou 404 e não foi adotada.

Adicionado fallback específico da Gazeta HD para Gazeta Vitória SD (`fallback_ids`), preservado nas sincronizações. Após duas falhas consecutivas de playlist, lista estagnada ou ausência de mídia nova por pelo menos 45 s, tenta a outra variante. A troca inicia nova geração/descontinuidade mesmo que a numeração da alternativa seja maior, mantendo o link público. O painel indica “origem alternativa”. Não troca para Gazeta de outra região. Alternância sequencial, dentro do mesmo slot de canal. Um período de pelo menos 45 s permite que a alternativa forme o buffer antes de acionar novamente o detector de ausência de mídia.

A recuperação rápida de trecho expirado foi restringida a downloads que não estão mais em andamento: um download lento ainda ativo conserva o prazo normal. Trabalho em andamento não é descartado antecipadamente só porque saiu da janela da playlist. Erros de rede passam a registrar tipo/errno da causa, sem URLs ou credenciais. 47 testes passaram, incluindo fallback após 404, troca para sequência maior e detector de mídia parada com intervalo de recuperação. Nova versão publicada; validação real em andamento. Falhas simultâneas de HD/SD continuam dependendo do fornecedor.

Resultado da validação final: Gazeta iniciou em cerca de 30 s, sem lacunas, mas HD voltou a falhar com HTTP 404. O fallback SD foi acionado automaticamente e também falhou; houve retorno automático à HD. A tentativa pública entregou somente 39,985 s antes de encerrar, portanto NÃO passou no critério de 180 s nem comprova estabilidade. A recuperação automática fica habilitada, mas a disponibilidade simultânea das variantes depende do fornecedor. Nenhuma entrada MPEG-TS ou rota direta alternativa foi ativada. Necessária origem saudável da mesma emissora para garantir continuidade.

## Gazeta em SD como origem principal

A pedido do usuário, configurada a variante `xtream-live-131175` (Globo TV Gazeta Vitória SD) como única origem da Gazeta no link público existente `47008573378b054daccc53f3042a3a08`. Chaves de HD e SD foram trocadas no catálogo, HD desativada e fallback removido de ambas; empacotamento de 6 s mantido (grupos reais de cerca de 10 s). Backup em `.migration-backups/gazeta-sd-only-*`. Não é redução por transcodificação local: usa a variante SD do fornecedor.

Primeiro teste direto SD com FFmpeg retornou 404, sem mídia. API do fornecedor registrou 4 conexões para limite 3, podendo incluir sessões anteriores de variantes ou reprodução externa; não se atribuiu a causa exclusivamente ao usuário. Gazeta foi pausada; em amostras de 15 s, a conta caiu de 3 para 2 conexões após 47 s e só então SD foi ativada. A entrada ainda retornou oito erros iniciais antes de começar a fornecer vídeo. O endereço SD foi conferido na M3U atual e corresponde ao publicado pelo fornecedor; nenhuma mudança de identificador foi encontrada.

Inspeção de um segmento SD confirmou H.264 852×480, áudio AAC, duração 10,013 s e bitrate total de aproximadamente 1,614 Mbps. Configuração preserva os demais canais; a validação prolongada acompanha separadamente erros de formação inicial e continuidade após entrada ao vivo.

Resultado dos testes SD: na primeira medição pública HTTPS, captura permaneceu avançando sem novas lacunas/erros após a formação inicial, mas FFmpeg entregou 170,167 s de mídia em 199,5 s, com dez linhas de aviso TLS; teste não aprovado para 180 s. API da conta registrou então duas conexões ativas, abaixo do limite três. Uma rota temporária de mídia por IP foi comparada com a mesma SD: entregou 178,833 s em 220,2 s, porém a captura passou a receber novos 404 após vários minutos de sinal contínuo. Portanto a comparação não demonstrou correção permanente; rota temporária retirada do nginx e arquivo de deploy removido. O candidato a mudança do botão CDN ficou somente em /tmp, não publicado. O link original e a SD como única origem permanecem ativos com tentativas automáticas de reconexão. Solicitada ao usuário a URL exata que funciona diretamente para comparar a mesma rota/conta, sem assumir que o comportamento observado no servidor seja idêntico ao do player dele.

## Origem G1 para o jornal da Gazeta Vitória

Usuário forneceu a página pública do vídeo 12395240. Metadados oficiais confirmaram `kind=live`, `subscriber_only=false`, `geofencing=false`, `encrypted=false`, sinal `g1tvgazetaesvix`, transmissão 5121. Página corresponde ao jornal de Vitória; não se presume programação contínua 24 horas. A URL estática sem sessão retornou 403. Solicitação anônima normal a `https://playback.video.globo.com/v4/video-session` retornou 200 e URLs de reprodução autorizadas, sem DRM. Três amostras receberam segmentos e sequência crescente; quadro inspecionado mostrou o Gazeta Meio Dia.

Implementado `globo_source.py`: sessão própria anônima, sem credenciais da assinatura, só HLS público ao vivo sem DRM, URLs de sessão somente na memória. Em renovação, tenta a outra CDN oferecida pela sessão; após usar as alternativas, solicita sessão nova. Integrado ao provedor suplementar por `globo_video_id`, sem publicar campos de origem no catálogo/API. Dockerfile inclui o módulo. 50 testes passaram, incluindo sessão nova, tentativa da outra CDN, isolamento de credenciais, roteamento após reload e rejeição de conteúdo protegido, assinante ou gravado.

Criado canal `public-tv-g1-12395240`, “TV Gazeta Vitória — Jornal ao vivo (G1)”, usando a chave pública original `47008573378b054daccc53f3042a3a08`. Origem IPTV SD foi desativada e recebeu chave nova. Empacotamento mantido; captura G1 usa limite independente da assinatura, junto com TV Vitória Record. Backup privado dos dois catálogos em `.migration-backups/gazeta-g1-*`. Serviço reiniciado. Validação local e HTTPS em andamento; não se afirma estabilidade completa apenas por iniciar a transmissão.

Validação final G1: link público HTTPS entregou 179,989 s de mídia em 172,0 s; loopback entregou 179,989 s em 171,4 s, ambos código 0. Captura terminou com zero lacunas e três falhas pontuais de playlist `RemoteDisconnected`, recuperadas. Cada consumidor registrou duas linhas de aviso inicial H.264 (“non-existing SPS 0 referenced in buffering period”); não houve aviso TLS nessas duas amostras. Resolução real 1152×648 H.264/AAC, amostra de ~2,8 Mbps e segmento de 8,213 s. Estado final: Gazeta G1, TV Vitória Record, Rural e Band News ao vivo, sem último erro e sem lacunas. Os testes limitados não garantem emissão G1 fora do horário do telejornal.

### Diagnóstico G1 após novo relato de tela preta — 2026-11-30

O canal G1 na chave original estava com 1202 tentativas e 82 lacunas; diagnósticos mostraram HTTP 404 nos segmentos e RemoteDisconnected nas playlists. O endpoint alternou entre playlist 200 e 503 por ausência de publicação recente. Amostras diretas das duas CDNs também apresentaram timeout, desconexão e 404; alguns segmentos recebidos continham H.264/AAC válidos em 1152×648, com imagem confirmada. Conectividade TCP IPv4 e IPv6 estava disponível; não se estabeleceu falha exclusiva do IPv6. Requisição pública via urllib retornou 403 enquanto curl recebeu 200, consistente com o bloqueio de cliente já registrado.

Experimento isolado com leitura incremental, prazo de download e quatro workers passou 53 testes, mas não formou buffer em 120 s. Repetição IPv4 também falhou. Solicitar quality=low retornou a mesma resolução; publicou oito segmentos, depois voltou a ficar instável. Experimento e testes adicionais removidos por não comprovarem melhora real. Nenhuma configuração de produção alterada, nenhum reinício realizado e chave pública preservada. A disponibilidade contínua desta origem a partir do servidor permanece não resolvida; distinguir falha da origem de falha de rota requer comparação simultânea com reprodução direta da página G1 em outra rede.

### Correção do transporte G1 — 30/11/2026

Usuário confirmou reprodução direta no G1 em sua rede. No servidor, a captura antiga acumulava 1.605 tentativas e 91 lacunas. Comparação do mesmo segmento recebeu 2,58 MB por IPv4 em 5,94 s, enquanto o cliente padrão levou 71,47 s; também houve desconexões nas duas famílias de IP. Uma captura isolada somente com IPv4 recebeu apenas dois segmentos em quatro minutos, com downloads de 69–89 s. Portanto, a falha não foi atribuída exclusivamente ao IPv6.

`globo_source.py` agora reutiliza uma conexão HTTP por thread para mídia, usa IPv4 nos hosts `*.video.globo.com`, mantém validação TLS/hostname e não altera as credenciais ou a sessão anônima pública. Leitura incremental limita o tempo do corpo da resposta e rejeita conteúdo incompleto; há uma nova tentativa com conexão nova em falhas de transporte. Erros HTTP continuam acionando a renovação da origem. Redirecionamentos preservam a URL final para resolver segmentos relativos. O relay também renova a sessão após falta prolongada de mídia quando existe apenas um identificador de canal, permitindo trocar entre as CDNs fornecidas pela Globo mesmo quando a playlist continua avançando.

Protótipo isolado: 25 segmentos em três minutos, zero lacunas e seis erros iniciais recuperados. 57 testes automatizados passaram, incluindo conexão reutilizada, mídia truncada, leitura lenta, redirecionamento, TLS e recuperação de canal sem fallback explícito. Backup do código anterior em `.migration-backups/gazeta-transport-20261130/`. Serviço reiniciado para carregar a correção; catálogo, origem G1 e link público mantidos.

Validação em produção: HTTPS público entregou 179,989 s de mídia em 168,6 s de observação (inclui reserva inicial), código 0. Gazeta terminou com 27 segmentos, reserva de 96 s, zero erros de captura e zero lacunas. FFmpeg registrou dois avisos iniciais H.264 sobre SPS; não houve aviso de transporte nessa amostra. Chromium no endereço público mostrou quadros avançando em sete intervalos consecutivos, zero recuperações e zero erros JavaScript. O avanço do tempo do vídeo no navegador ficou abaixo do tempo de observação; não se considera essa medição uma garantia de fluidez em tempo real. Band News, Rural e TV Vitória também estavam ao vivo, sem erros ou lacunas após o reinício. A observação é limitada e não garante disponibilidade futura da origem nem transmissão G1 fora dos horários em que ela publica sinal.
