<script setup>
/**
 * 页面卡片容器：统一卡片式布局（圆角 8px、白色底、轻阴影）。
 * 为什么封装：9 个业务模块 20+ 页面，标题区与内容区的间距必须一致，
 * 否则会出现“每个页面看起来都不一样”的割裂感。
 */
defineProps({
  title: { type: String, default: '' },
  subtitle: { type: String, default: '' },
})
</script>

<template>
  <section class="page-card">
    <header v-if="title" class="page-card__header">
      <div>
        <h3 class="page-card__title">{{ title }}</h3>
        <p v-if="subtitle" class="page-card__subtitle">{{ subtitle }}</p>
      </div>
      <div class="page-card__extra">
        <slot name="extra" />
      </div>
    </header>

    <div class="page-card__body">
      <slot />
    </div>
  </section>
</template>

<style scoped>
.page-card {
  padding: var(--acc-gap-base);
  background-color: var(--acc-bg-card);
  border-radius: var(--acc-radius-base);
  box-shadow: var(--acc-shadow-card);
}

.page-card__header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  margin-bottom: var(--acc-gap-base);
}

.page-card__title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--acc-text-primary);
}

.page-card__subtitle {
  margin: var(--acc-gap-xs) 0 0;
  font-size: 12px;
  color: var(--acc-text-secondary);
}
</style>
