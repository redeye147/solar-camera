// 全ページ共通の、いちばん上のバー（← 戻る / 🏠 メニュー / ✕ 閉じる）。
// LINE の中のブラウザには戻る・閉じるのボタンが出ないことがあるため、ページの側に付ける。
(function(){
  var isMenu=/\/menu\.html$/.test(location.pathname);
  var phone=/Android|iPhone|iPad|Mobile|Line\//i.test(navigator.userAgent), inLine=/\bLine\//i.test(navigator.userAgent);
  var css=document.createElement('style');
  css.textContent='#navbar{position:sticky;top:0;z-index:50;display:flex;gap:8px;align-items:center;background:#111e;padding:8px 0;margin:-8px 0 8px;font-family:sans-serif;}'
    +'#navbar button,#navbar a{margin:0;background:#222;color:#eee;border:1px solid #555;border-radius:18px;padding:8px 14px;font-size:14px;line-height:1.2;text-decoration:none;cursor:pointer;white-space:nowrap;}'
    +'#navbar button.close{margin-left:auto;}#navmsg{position:fixed;left:16px;right:16px;bottom:24px;z-index:60;background:#333;color:#fff;border:1px solid #777;border-radius:10px;padding:12px;font:14px/1.6 sans-serif;text-align:center;}';
  document.head.appendChild(css);
  var bar=document.createElement('div');bar.id='navbar';
  function add(tag,text,cls){var e=document.createElement(tag);e.textContent=text;if(cls)e.className=cls;if(tag==='button')e.type='button';bar.appendChild(e);return e;}
  if(history.length>1)add('button','← 戻る').onclick=function(){history.back();};
  if(!isMenu)add('a','🏠 メニュー').href='/menu.html';
  if(phone)add('button','✕ 閉じる','close').onclick=function(){
    window.close();
    // 閉じられないブラウザもある。LINE ならトークの一覧へ移り、ほかは案内を出す
    setTimeout(function(){
      if(document.hidden)return;
      if(inLine)location.href='https://line.me/R/nv/chat';
      setTimeout(function(){
        if(document.hidden||document.getElementById('navmsg'))return;
        var m=document.createElement('div');m.id='navmsg';
        m.textContent='このブラウザでは、ボタンで閉じられません。スマホの「戻る」の操作か、画面の端からのスワイプで閉じてください。';
        document.body.appendChild(m);setTimeout(function(){m.remove();},6000);
      },inLine?1500:0);
    },400);
  };
  if(bar.children.length)document.body.insertBefore(bar,document.body.firstChild);
})();
