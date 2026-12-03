document.addEventListener('DOMContentLoaded',function(){
  var b=document.querySelector('.menu-btn'),n=document.querySelector('nav.main');
  if(b&&n)b.addEventListener('click',function(){var o=n.classList.toggle('open');b.setAttribute('aria-expanded',o)});
  document.querySelectorAll('form[data-confirm]').forEach(function(f){
    f.addEventListener('submit',function(e){if(!confirm(f.dataset.confirm))e.preventDefault()})});
  document.querySelectorAll('[data-all]').forEach(function(btn){
    btn.addEventListener('click',function(){document.querySelectorAll('input[type=radio][value="'+btn.dataset.all+'"]').forEach(function(r){r.checked=true})})});
  document.querySelectorAll('[data-session-select]').forEach(function(select){
    var form=select.form,timing=form.querySelector('[data-session-timing]'),extra=form.querySelectorAll('[data-extra-session]');
    function update(){
      var option=select.options[select.selectedIndex],custom=option&&option.value==='Extra Session';
      if(timing)timing.textContent=option&&option.value?option.dataset.timing:'';
      extra.forEach(function(box){
        box.hidden=!custom;
        box.querySelectorAll('input').forEach(function(input){input.required=custom;input.disabled=!custom});
      });
    }
    select.addEventListener('change',update);update();
  });
  document.querySelectorAll('[data-subject-select]').forEach(function(select){
    var other=select.form.querySelector('[data-other-subject]');
    function update(){
      var custom=!select.value;
      other.hidden=!custom;
      other.querySelectorAll('input,select').forEach(function(field){field.required=custom;field.disabled=!custom});
    }
    select.addEventListener('change',update);update();
  });
});

/* Task boards show Employee and Faculty Accept / Reject / progress changes without a manual refresh */
document.addEventListener('DOMContentLoaded',function(){
  var el=document.getElementById('task-poll'); if(!el||!window.fetch)return;
  var cls={Completed:'ok',Rejected:'bad',Accepted:'info','In Progress':'info',Assigned:'warn'};
  var label={Assigned:'Pending'};
  function tick(){
    fetch(el.dataset.url,{credentials:'same-origin',headers:{'Accept':'application/json'}}).then(function(r){return r.ok?r.json():null}).then(function(d){
      if(!d)return;
      Object.keys(d.tasks).forEach(function(id){
        var t=d.tasks[id],p=document.querySelector('[data-task-status="'+id+'"]'),b=document.querySelector('[data-task-progress="'+id+'"]');
        var text=label[t.status]||t.status;
        if(p&&p.textContent!==text){p.textContent=text;p.className='pill '+(cls[t.status]||'')}
        if(b)b.style.width=t.progress+'%';
      });
      Object.keys(d.counts).forEach(function(s){var c=document.querySelector('[data-count="'+s+'"]'); if(c)c.textContent=d.counts[s]});
    }).catch(function(){});
  }
  setInterval(tick,8000);
});
