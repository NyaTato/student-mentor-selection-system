<template>
  <picture class="campus-building-art-frame">
    <source
      type="image/webp"
      srcset="/images/campus-building-lineart-480.webp 480w, /images/campus-building-lineart-1024.webp 1024w, /images/campus-building-lineart-1440.webp 1440w"
      sizes="(max-width: 600px) 68vw, (max-width: 1024px) 54vw, 640px"
    />
    <img
      class="campus-building-art"
      src="/images/campus-building-lineart-detailed.png"
      alt="校园教学楼与林荫景观线稿"
      decoding="async"
      loading="lazy"
    />
  </picture>
</template>
<style scoped>
.campus-building-art-frame { display:block; width:min(100%, 640px); }
.campus-building-art { display:block; width:100%; height:auto; object-fit:contain; opacity:.92; }
</style>
