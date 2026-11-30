/* Webcam capture for live photographs (works on laptops; phones can also use their camera via the file button). */
document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('[data-camera]').forEach(function (box) {
    var input = box.querySelector('input[type=file]'), live = box.querySelector('.cam-live'),
        video = box.querySelector('video'), prev = box.querySelector('.cam-preview'), stream = null;
    function show(file) {
      if (!file) return;
      prev.src = URL.createObjectURL(file); prev.hidden = false;
    }
    function stop() {
      if (stream) { stream.getTracks().forEach(function (t) { t.stop(); }); stream = null; }
      live.hidden = true;
    }
    input.addEventListener('change', function () { show(input.files[0]); });
    box.querySelector('[data-cam-start]').addEventListener('click', function () {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        alert('This browser cannot open the camera here. Use the "Take / choose photo" button instead.'); return;
      }
      navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user' }, audio: false }).then(function (s) {
        stream = s; video.srcObject = s; live.hidden = false; video.play();
      }).catch(function () { alert('Camera permission was blocked. Allow the camera for this site, or use the photo button.'); });
    });
    box.querySelector('[data-cam-snap]').addEventListener('click', function () {
      var c = document.createElement('canvas');
      c.width = video.videoWidth || 640; c.height = video.videoHeight || 480;
      c.getContext('2d').drawImage(video, 0, 0, c.width, c.height);
      c.toBlob(function (blob) {
        var file = new File([blob], 'photo-' + Date.now() + '.jpg', { type: 'image/jpeg' });
        var dt = new DataTransfer(); dt.items.add(file); input.files = dt.files;
        show(file); stop();
      }, 'image/jpeg', 0.88);
    });
    box.querySelector('[data-cam-stop]').addEventListener('click', stop);
    window.addEventListener('pagehide', stop);
  });
});
