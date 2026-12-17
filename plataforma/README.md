# Olympia Social: plataforma de agendamento

Um "mLabs" da agência, rodando no seu computador. Pelo navegador você:

- cadastra os **clientes** e conecta Facebook, Instagram e LinkedIn de cada um;
- cria posts com **legenda, imagens (carrossel), data e hora**, com prévia e
  contador de caracteres, e pode usar um texto diferente por rede;
- vê tudo num **calendário do mês**, com cor por cliente e status de cada rede;
- **puxa sozinha do Google Drive** o pauteiro (legendas) e as artes do mês;
- **importa a planilha do mês** inteira de uma vez (mesmo formato de antes);
- dá acesso à **equipe**, com login e senha para cada pessoa.

A plataforma publica sozinha:

| Rede | Como sai | Computador precisa estar ligado? |
|---|---|---|
| **Facebook** | Assim que você agenda, o post vai para o **Planejador do próprio Facebook** com data marcada | **Não.** Só no momento de agendar |
| **Instagram** | A plataforma publica no horário | **Sim**, com a plataforma aberta |
| **LinkedIn** | A plataforma publica no horário | **Sim**, com a plataforma aberta |

> O Instagram e o LinkedIn não permitem agendamento pela API, então alguém
> precisa publicar na hora. Quem faz isso é o seu computador. Se ele estiver
> desligado no horário, **o post sai assim que o PC for ligado** e a plataforma
> abrir, não importa quanto tempo tenha passado.

---

## Passo 1: Atualizar o código no computador

Na pasta onde está o projeto Olympia no seu PC (ex.: `C:\MetaAPI\Olympia`):

- **Se você usa git:** abra o terminal na pasta e rode `git pull`.
- **Se não usa:** no GitHub, abra o repositório Olympia → botão verde **Code** →
  **Download ZIP**, e extraia por cima da pasta antiga. Os seus arquivos
  `config_*.py` e `.env` não são apagados, porque eles não estão no ZIP.

## Passo 2: Instalar o que falta (uma vez só)

Abra o **Prompt de Comando** na pasta do projeto e rode:

```bat
pip install -r requirements.txt
```

## Passo 3: Ligar a plataforma

Dê **dois cliques** em **`iniciar_plataforma.bat`**, na pasta do projeto.

- Abre uma janela preta com a mensagem *"Olympia Social está no ar"*. **Deixe essa janela aberta.** Se você fechar, a plataforma desliga.
- O navegador abre sozinho em **http://localhost:8000**.

No **primeiro acesso**, crie o seu usuário (nome, e-mail e senha).

## Passo 4: Cadastrar um cliente e conectar as redes

1. **Clientes → + Novo cliente**: escreva o nome (ex.: *Brumar Alimentos*) e escolha uma cor → **Cadastrar**.
2. Role até **"Preenchimento automático do Facebook e Instagram"**:
   - No [Explorador da Graph API](https://developers.facebook.com/tools/explorer/),
     escolha o app **Superbot**, clique em **"Obter token de acesso do usuário"**,
     adicione as 6 permissões listadas na tela e clique em **Gerar token**,
     marcando a Página do cliente.
   - Cole o **token de usuário** e o **ID da Página** (o da Brumar é `328992133823732`).
   - Clique em **Buscar e conectar**. A plataforma pega sozinha o token da
     Página (que não expira) e o ID do Instagram, e mostra o @ conectado.
     O token de usuário não fica salvo.
3. Clique em **Testar conexões** (no topo). Deve aparecer "Facebook ok" e "Instagram ok".
4. **LinkedIn:** quando o LinkedIn aprovar o pedido da Community Management API,
   preencha o **Autor** (`urn:li:organization:<ID da página>`) e o **Token**.
   Anote a data em que o token vence: ele dura 60 dias.

## Passo 5: Criar posts

**Pelo calendário:** passe o mouse sobre um dia e clique no **+**, ou use **+ Novo post**.

1. Escolha o **cliente**. Só ficam disponíveis as redes que estão conectadas.
2. Marque as **redes**, a **data** e a **hora**.
3. Escreva a **legenda**. Nas abas *"Só Instagram"*, *"Só Facebook"* e *"Só LinkedIn"* dá para
   escrever um texto diferente para cada rede.
4. **Imagens:** clique ou arraste. Mais de uma vira carrossel.
5. Escolha uma opção:
   - **Agendar**: sai sozinho no horário;
   - **Salvar rascunho**: fica guardado sem publicar;
   - **Publicar agora**: publica na hora.

Se faltar algo (ex.: Instagram sem imagem), o post fica como rascunho e a tela
diz exatamente o que corrigir.

**Pela planilha (o mês inteiro de uma vez):** vá em **Importar planilha**,
escolha o cliente, a planilha (`.xlsx`) e selecione **todas as imagens** citadas
nela → **Importar**. As colunas são as mesmas de antes (`id`, `publish_at`,
`platforms`, `text`, `images` etc.). Importar de novo não duplica nada.

## Passo 5b: Puxar o mês direto do Google Drive (pauteiro + artes)

A plataforma lê a pasta do mês no Drive e cria um post por legenda do
pauteiro, com a arte do mesmo dia.

**Como a pasta precisa estar** (é o padrão do pauteiro da agência):
- **Pauteiro** em Google Slides (pode ser Google Docs, PDF ou TXT), com um
  slide por post contendo `Data de publicação: 15/12`, `Rede: Instagram` e a
  legenda logo abaixo. Se o slide tiver `Horário: 18h`, ela usa esse horário;
  se não tiver, usa o **horário padrão** do cliente.
- **Artes com o nome da data**: `15.12.png`, `15.12.jpg` etc. Mais de uma no
  mesmo dia vira **carrossel**: `15.12.png`, `15.12-1.png`, `15.12-2.png`.

**Configurar (uma vez):**
1. **Configurações → Google Drive**: siga os 6 passos da tela (criar o
   projeto no Google Cloud, ativar a Drive API, baixar o arquivo de
   credenciais, enviar e clicar em **Conectar conta Google**). Use uma conta
   que tenha acesso às pastas dos clientes. A plataforma só lê, nunca altera nada no Drive.
2. Em **Clientes → (cliente) → Google Drive**: cole o **link da pasta do
   mês**, ajuste o **horário padrão** e escolha se os posts entram como
   **rascunho** (recomendado) ou **já agendados**. Salve.

**Usar:**
- Clique em **Buscar agora** na página do cliente. Ou marque **"Conferir a
  pasta sozinho a cada 30 minutos"** para que artes e legendas novas entrem
  sozinhas.
- O resultado mostra o que entrou, o que já estava, as datas que já
  passaram e os problemas (ex.: **"falta a arte 18.12.png"**). Quando a arte
  chegar na pasta, a próxima busca cria o post.
- **Ajustou uma legenda no pauteiro depois de importar?** Na próxima busca a
  plataforma atualiza o post, desde que ninguém tenha editado o texto na
  plataforma e o post ainda não tenha saído.
- **Trocou uma arte depois de importar?** Exclua o post na plataforma e
  clique em Buscar agora, que ele é criado de novo com a arte nova.
- Todo mês, troque o link da pasta para a do mês novo.

**Sem configurar o Google (o jeito mais simples):**
1. No Google Drive, clique com o botão direito na **pasta do mês** → **Fazer download**.
   O Drive baixa um **.zip** com tudo (o Slides vem como PowerPoint).
2. Na plataforma: **Importar → Pauteiro + artes** → escolha o cliente →
   selecione o **ZIP** → **Importar pauteiro**. Não precisa extrair nada.

Se o Drive avisar que não conseguiu converter o pauteiro, baixe o Slides
separado (**Arquivo → Fazer download → PDF**) e envie o PDF junto com o ZIP.

## Passo 6: Acompanhar

- **Calendário:** cada post mostra o horário, o cliente e um ícone por rede. A bolinha no ícone indica o status:
  🟣 agendado · 🟢 publicado · 🔴 precisa de atenção.
- **Posts → Precisam de atenção:** aqui aparece o que falhou, com o motivo.
  Corrija (ex.: troque a imagem) e clique em **Tentar de novo**.
- Um post **já publicado não pode ser editado**. Para algo parecido, use **Duplicar**.
- **Editar ou excluir** um post que já estava no Planejador do Facebook cancela
  lá automaticamente, e a plataforma agenda de novo com a versão nova.

## Passo 7: Ligar sozinha quando o Windows iniciar (recomendado)

1. Clique com o botão direito em `iniciar_plataforma.bat` → **Criar atalho**.
2. Aperte **Windows + R**, digite **`shell:startup`** e aperte Enter. Abre uma pasta.
3. **Arraste o atalho** para essa pasta.

Pronto. Sempre que o computador ligar, a plataforma liga junto.
Nas configurações de energia do Windows, coloque **"Suspender: Nunca"**
quando o PC estiver na tomada. Se o computador dormir, o Instagram e o LinkedIn não saem.

## Equipe acessando de outros computadores do escritório (opcional)

1. Clique com o botão direito no `iniciar_plataforma.bat` → **Editar** e troque
   a linha `python -m plataforma %*` por `python -m plataforma --rede %*`. Salve.
2. Ligue de novo. Se o Windows perguntar sobre o Firewall, clique em **Permitir**
   (rede privada).
3. A janela preta mostra o endereço, por exemplo `http://192.168.0.15:8000`. Quem
   está na mesma rede (Wi-Fi do escritório) abre esse endereço e entra com o
   próprio login (crie em **Equipe**).

## Cuidados

- **Tudo fica na pasta `plataforma_dados`**: o banco, as imagens e os tokens dos
  clientes. **Faça backup** dessa pasta de vez em quando (copiar para um pendrive
  ou para o Drive já resolve) e **não compartilhe** a pasta, porque os tokens
  estão nela.
- **Não use a planilha do GitHub (modo nuvem) e a plataforma para o mesmo cliente
  ao mesmo tempo.** Escolha um dos dois por cliente, senão o mesmo post pode sair duas vezes.
- **Token do LinkedIn vence a cada 60 dias.** Quando vencer, o post falha com
  "token inválido". Gere outro e cole no cadastro do cliente.

## Ainda não tem (próximas versões)

Relatórios de desempenho, caixa de entrada (comentários e mensagens), aprovação
pelo cliente, Stories, e Reels/vídeo vindos do Drive (hoje o Drive traz só
imagens; vídeo precisa de link público no post).
