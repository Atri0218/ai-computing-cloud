<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import PageCard from '@/components/PageCard.vue'
import { agentPlatformApi } from '@/api'

const ARCH_LABELS = {
  react: 'ReAct',
  plan_execute: 'Plan & Execute',
  router_skill: 'Router + Skill',
}

const loading = ref(false)
const activeTab = ref('models')
const models = ref([])
const configs = ref([])
const selectedAgentKey = ref('')
const dialogVisible = ref(false)
const editingId = ref(null)

const form = reactive({
  code: '',
  provider_name: '通义千问',
  model_name: 'qwen3.8-flash',
  base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  api_key: '',
  is_default: false,
  enabled: true,
})

const configForm = reactive({
  name: '',
  model_service_id: null,
  temperature: 0.2,
  knowledge_enabled: true,
  system_prompt: '',
  enabled: true,
})

const selectedConfig = computed(
  () => configs.value.find((item) => item.agent_key === selectedAgentKey.value) ?? null,
)

async function loadAll() {
  loading.value = true
  try {
    const [modelRows, configRows] = await Promise.all([
      agentPlatformApi.listModels(),
      agentPlatformApi.listAgentConfigs(),
    ])
    models.value = modelRows
    configs.value = configRows
    if (!selectedAgentKey.value && configRows.length) {
      selectAgent(configRows[0])
    } else if (selectedAgentKey.value) {
      selectAgent(configRows.find((item) => item.agent_key === selectedAgentKey.value))
    }
  } finally {
    loading.value = false
  }
}

function selectAgent(config) {
  if (!config) return
  selectedAgentKey.value = config.agent_key
  Object.assign(configForm, {
    name: config.name,
    model_service_id: config.model_service_id,
    temperature: Number(config.temperature),
    knowledge_enabled: config.knowledge_enabled,
    system_prompt: config.system_prompt,
    enabled: config.enabled,
  })
}

function resetForm() {
  editingId.value = null
  Object.assign(form, {
    code: '',
    provider_name: '通义千问',
    model_name: 'qwen3.8-flash',
    base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    api_key: '',
    is_default: !models.value.length,
    enabled: true,
  })
}

function openCreate() {
  resetForm()
  dialogVisible.value = true
}

function openEdit(row) {
  editingId.value = row.id
  Object.assign(form, {
    code: row.code,
    provider_name: row.provider_name,
    model_name: row.model_name,
    base_url: row.base_url,
    api_key: '',
    is_default: row.is_default,
    enabled: row.enabled,
  })
  dialogVisible.value = true
}

async function saveModel() {
  if (!editingId.value && !form.api_key.trim()) {
    ElMessage.warning('新增模型服务必须填写 API Key')
    return
  }
  if (editingId.value) {
    const payload = {
      provider_name: form.provider_name,
      model_name: form.model_name,
      base_url: form.base_url,
      enabled: form.enabled,
    }
    if (form.api_key.trim()) payload.api_key = form.api_key.trim()
    await agentPlatformApi.updateModel(editingId.value, payload)
  } else {
    await agentPlatformApi.createModel({
      code: form.code,
      provider_name: form.provider_name,
      model_name: form.model_name,
      base_url: form.base_url,
      api_key: form.api_key.trim(),
      is_default: form.is_default,
      enabled: form.enabled,
    })
  }
  dialogVisible.value = false
  ElMessage.success(editingId.value ? '模型服务已更新' : '模型服务已新增')
  await loadAll()
}

async function importEnv() {
  await agentPlatformApi.importQwenFromEnv()
  ElMessage.success('已从系统环境导入通义模型服务')
  await loadAll()
}

async function testModel(row) {
  const result = await agentPlatformApi.testModel(row.id)
  if (result.success) ElMessage.success(result.message)
  else ElMessage.error(result.message)
  await loadAll()
}

async function setDefault(row) {
  await agentPlatformApi.setDefault(row.id)
  ElMessage.success(`${row.model_name} 已设为默认模型`)
  await loadAll()
}

async function removeModel(row) {
  try {
    await ElMessageBox.confirm(
      `删除模型服务「${row.provider_name} / ${row.model_name}」？`,
      '删除模型服务',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await agentPlatformApi.removeModel(row.id)
  ElMessage.success('模型服务已删除')
  await loadAll()
}

async function saveConfig() {
  if (!selectedConfig.value) return
  await agentPlatformApi.updateAgentConfig(selectedAgentKey.value, {
    name: configForm.name,
    system_prompt: configForm.system_prompt,
    temperature: Number(configForm.temperature).toFixed(2),
    knowledge_enabled: configForm.knowledge_enabled,
    model_service_id: configForm.model_service_id || null,
    enabled: configForm.enabled,
  })
  ElMessage.success('Agent 编排已保存，下一次运行立即生效')
  await loadAll()
}

function configFlowLabel(config) {
  return config.flow.map((item) => item.label).join(' → ')
}

onMounted(loadAll)
</script>

<template>
  <div class="platform-page" v-loading="loading">
    <PageCard
      title="智能体平台"
      subtitle="维护模型服务与 Agent 编排；API Key 加密保存，页面不会回显原文"
    >
      <el-tabs v-model="activeTab">
        <el-tab-pane label="模型服务管理" name="models">
          <div class="model-toolbar">
            <div>
              <strong>已配置模型</strong>
              <span>统一管理服务商、模型、兼容接口地址和默认模型</span>
            </div>
            <div class="model-toolbar__actions">
              <el-button @click="importEnv">从系统环境导入通义</el-button>
              <el-button type="primary" @click="openCreate">新增模型服务</el-button>
            </div>
          </div>

          <el-table :data="models" empty-text="尚未配置模型服务" border>
            <el-table-column prop="provider_name" label="服务商" min-width="120" />
            <el-table-column prop="model_name" label="模型" min-width="180" />
            <el-table-column label="密钥状态" width="110">
              <template #default="{ row }">
                <el-tag type="success" effect="plain">
                  {{ row.key_configured ? '已保存' : '未配置' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="base_url" label="兼容接口地址" min-width="280" show-overflow-tooltip />
            <el-table-column label="运行状态" width="130">
              <template #default="{ row }">
                <el-tag v-if="row.is_default" type="primary">默认模型</el-tag>
                <el-tag v-else :type="row.enabled ? 'info' : 'danger'" effect="plain">
                  {{ row.enabled ? '启用' : '停用' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="最近测试" min-width="180" show-overflow-tooltip>
              <template #default="{ row }">
                <span>{{ row.last_test_message || '尚未测试' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="300" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" @click="testModel(row)">测试</el-button>
                <el-button v-if="!row.is_default" link @click="setDefault(row)">设为默认</el-button>
                <el-button link @click="openEdit(row)">编辑</el-button>
                <el-button link type="danger" @click="removeModel(row)">删除</el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <el-tab-pane label="智能体编排" name="orchestration">
          <div class="orchestration">
            <aside class="agent-list">
              <button
                v-for="config in configs"
                :key="config.agent_key"
                type="button"
                class="agent-list__item"
                :class="{ 'agent-list__item--active': selectedAgentKey === config.agent_key }"
                @click="selectAgent(config)"
              >
                <el-tag size="small" effect="plain">{{ ARCH_LABELS[config.architecture] }}</el-tag>
                <strong>{{ config.name }}</strong>
                <span>{{ configFlowLabel(config) }}</span>
              </button>
            </aside>

            <div v-if="selectedConfig" class="editor">
              <div class="editor__top">
                <div>
                  <h3>{{ selectedConfig.name }}</h3>
                  <el-tag effect="plain">{{ ARCH_LABELS[selectedConfig.architecture] }}</el-tag>
                </div>
                <el-button type="primary" @click="saveConfig">保存编排</el-button>
              </div>

              <div class="flow-strip">
                <template v-for="(step, index) in selectedConfig.flow" :key="step.key">
                  <div class="flow-node">
                    <span>STEP {{ String(index + 1).padStart(2, '0') }}</span>
                    <strong>{{ step.label }}</strong>
                    <small>{{ step.description }}</small>
                  </div>
                  <span v-if="index < selectedConfig.flow.length - 1" class="flow-arrow">→</span>
                </template>
              </div>

              <el-form label-position="top" class="config-form">
                <div class="config-grid">
                  <el-form-item label="智能体名称">
                    <el-input v-model="configForm.name" maxlength="128" />
                  </el-form-item>
                  <el-form-item label="指定模型服务">
                    <el-select v-model="configForm.model_service_id" clearable placeholder="使用默认模型">
                      <el-option
                        v-for="model in models"
                        :key="model.id"
                        :label="`${model.provider_name} · ${model.model_name}`"
                        :value="model.id"
                        :disabled="!model.enabled"
                      />
                    </el-select>
                  </el-form-item>
                </div>

                <div class="config-grid config-grid--meta">
                  <el-form-item label="模型温度">
                    <div class="temperature">
                      <el-slider v-model="configForm.temperature" :min="0" :max="1" :step="0.05" />
                      <span>{{ Number(configForm.temperature).toFixed(2) }}</span>
                    </div>
                  </el-form-item>
                  <el-form-item label="知识检索">
                    <el-switch
                      v-model="configForm.knowledge_enabled"
                      active-text="允许调用 RAG"
                      inactive-text="禁用 RAG"
                    />
                  </el-form-item>
                  <el-form-item label="Agent 状态">
                    <el-switch v-model="configForm.enabled" active-text="启用" inactive-text="停用" />
                  </el-form-item>
                </div>

                <el-form-item label="系统提示词">
                  <el-input
                    v-model="configForm.system_prompt"
                    type="textarea"
                    :rows="10"
                    maxlength="8000"
                    show-word-limit
                  />
                </el-form-item>
              </el-form>
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </PageCard>

    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? '编辑模型服务' : '新增模型服务'"
      width="620px"
      destroy-on-close
    >
      <el-form label-position="top">
        <div class="dialog-grid">
          <el-form-item label="配置编码" required>
            <el-input v-model="form.code" :disabled="Boolean(editingId)" placeholder="qwen-main" />
          </el-form-item>
          <el-form-item label="服务商" required>
            <el-input v-model="form.provider_name" placeholder="通义千问" />
          </el-form-item>
        </div>
        <el-form-item label="模型 ID" required>
          <el-input v-model="form.model_name" placeholder="qwen3.8-flash" />
        </el-form-item>
        <el-form-item label="OpenAI 兼容接口地址" required>
          <el-input v-model="form.base_url" />
        </el-form-item>
        <el-form-item :label="editingId ? 'API Key（留空不修改）' : 'API Key'" :required="!editingId">
          <el-input v-model="form.api_key" type="password" show-password autocomplete="new-password" />
        </el-form-item>
        <div class="dialog-flags">
          <el-checkbox v-if="!editingId" v-model="form.is_default">设为默认模型</el-checkbox>
          <el-checkbox v-model="form.enabled">启用此模型</el-checkbox>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" @click="saveModel">保存配置</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.platform-page {
  display: grid;
  gap: var(--acc-gap-base);
}

.model-toolbar,
.editor__top,
.dialog-flags {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.model-toolbar {
  margin-bottom: 16px;
}

.model-toolbar > div:first-child {
  display: grid;
  gap: 4px;
}

.model-toolbar span {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}

.model-toolbar__actions {
  display: flex;
  gap: 8px;
}

.orchestration {
  display: grid;
  grid-template-columns: 250px minmax(0, 1fr);
  gap: 18px;
}

.agent-list {
  display: grid;
  align-content: start;
  gap: 10px;
}

.agent-list__item {
  display: grid;
  gap: 8px;
  padding: 15px;
  text-align: left;
  color: var(--el-text-color-primary);
  cursor: pointer;
  background: var(--el-fill-color-blank);
  border: 1px solid var(--el-border-color);
  border-radius: 10px;
}

.agent-list__item:hover,
.agent-list__item--active {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}

.agent-list__item span {
  overflow: hidden;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.editor {
  min-width: 0;
  padding: 18px;
  background: var(--el-fill-color-lighter);
  border-radius: 12px;
}

.editor__top > div {
  display: flex;
  gap: 10px;
  align-items: center;
}

.editor__top h3 {
  margin: 0;
}

.flow-strip {
  display: flex;
  gap: 8px;
  align-items: stretch;
  padding: 14px 0 20px;
  overflow-x: auto;
}

.flow-node {
  display: grid;
  flex: 1;
  min-width: 145px;
  gap: 5px;
  padding: 12px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color);
  border-radius: 9px;
}

.flow-node span,
.flow-node small {
  color: var(--el-text-color-secondary);
  font-size: 11px;
}

.flow-arrow {
  align-self: center;
  color: var(--el-color-primary);
}

.config-form {
  padding-top: 8px;
  border-top: 1px solid var(--el-border-color);
}

.config-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

.config-grid--meta {
  grid-template-columns: 1.2fr 1fr 0.8fr;
}

.config-grid :deep(.el-select) {
  width: 100%;
}

.temperature {
  display: grid;
  grid-template-columns: 1fr 48px;
  gap: 12px;
  align-items: center;
  width: 100%;
}

.temperature span {
  color: var(--el-text-color-secondary);
}

.dialog-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}

.dialog-flags {
  justify-content: flex-start;
}

@media (max-width: 980px) {
  .orchestration,
  .config-grid,
  .config-grid--meta,
  .dialog-grid {
    grid-template-columns: 1fr;
  }

  .agent-list {
    grid-template-columns: 1fr;
  }
}
</style>
