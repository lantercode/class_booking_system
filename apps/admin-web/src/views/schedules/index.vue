<template>
  <div class="page-container">
    <div class="page-header">
      <h2>排期管理</h2>
      <div style="display: flex; gap: 8px; align-items: center">
        <el-segmented
          v-model="viewMode"
          :options="[
            { label: '列表', value: 'list' },
            { label: '日历', value: 'calendar' },
          ]"
          size="default"
        />
        <el-button type="primary" @click="showCreateDialog"> 新增 </el-button>
        <el-button
          v-if="viewMode === 'list'"
          type="danger"
          :disabled="selectedRows.length === 0"
          @click="handleBatchDelete"
        >
          批量删除
        </el-button>
      </div>
    </div>

    <div v-if="viewMode === 'list'" class="filter-bar">
      <el-input
        v-model="courseNameFilter"
        placeholder="搜索课程名称"
        style="width: 240px"
        clearable
        @change="handleSearch"
        @clear="handleSearch"
      >
        <template #suffix>
          <el-icon class="search-icon" style="cursor: pointer" @click="handleSearch">
            <Search />
          </el-icon>
        </template>
      </el-input>
      <el-select
        v-model="teacherFilter"
        placeholder="筛选教师"
        style="width: 180px"
        clearable
        @change="handleSearch"
      >
        <el-option v-for="t in teachers" :key="t.id" :label="t.nickname || t.phone" :value="t.id" />
      </el-select>
      <el-select
        v-model="statusFilter"
        placeholder="排期状态"
        style="width: 140px"
        clearable
        @change="handleSearch"
      >
        <el-option label="待上课" value="pending" />
        <el-option label="上课中" value="ongoing" />
        <el-option label="已取消" value="cancelled" />
        <el-option label="已完成" value="finished" />
      </el-select>
      <div v-if="viewMode === 'list'" style="width: 240px">
        <el-date-picker
          v-model="dateRange"
          type="daterange"
          range-separator="至"
          start-placeholder="开始日期"
          end-placeholder="结束日期"
          style="width: 100%"
          @change="handleSearch"
        />
      </div>
    </div>

    <div v-if="loadError" class="list-error-block">
      <el-result icon="error" title="加载排期列表失败" :sub-title="loadError">
        <template #extra>
          <el-button type="primary" @click="fetchSchedules">重试</el-button>
        </template>
      </el-result>
    </div>

    <el-table
      v-if="!loadError && viewMode === 'list'"
      v-loading="loading"
      :data="schedules"
      stripe
      style="width: 100%"
      empty-text="暂无数据"
      @selection-change="handleSelectionChange"
    >
      <el-table-column type="selection" width="55" />
      <el-table-column type="index" label="序号" width="60" />
      <el-table-column label="课程" width="140" show-overflow-tooltip>
        <template #default="{ row }">
          {{ getCourseName(row.course_id) }}
        </template>
      </el-table-column>
      <el-table-column label="教师" width="100" show-overflow-tooltip>
        <template #default="{ row }">
          {{ getTeacherName(row.teacher_id) }}
        </template>
      </el-table-column>
      <el-table-column label="教室" width="100" show-overflow-tooltip>
        <template #default="{ row }">
          {{ getClassroomName(row.classroom_id) }}
        </template>
      </el-table-column>
      <el-table-column label="日期" width="120" show-overflow-tooltip>
        <template #default="{ row }">
          {{ formatDate(row.start_at) }}
        </template>
      </el-table-column>
      <el-table-column label="时间" width="160" show-overflow-tooltip>
        <template #default="{ row }">
          {{ formatTime(row.start_at) }} - {{ formatTime(row.end_at) }}
        </template>
      </el-table-column>
      <el-table-column label="预约" width="140" show-overflow-tooltip>
        <template #default="{ row }">
          <el-progress
            :percentage="row.capacity ? Math.round((row.booked_count / row.capacity) * 100) : 0"
            :color="row.booked_count >= row.capacity ? '#d4847a' : '#c9a66b'"
          />
          <span style="font-size: 12px; color: #8e8579"
            >{{ row.booked_count }}/{{ row.capacity }}</span
          >
        </template>
      </el-table-column>
      <el-table-column label="状态" width="100">
        <template #default="{ row }">
          <el-tag v-if="row.display_status === 1" type="success" size="small"> 待上课 </el-tag>
          <el-tag v-else-if="row.display_status === 2" type="primary" size="small"> 上课中 </el-tag>
          <el-tag v-else-if="row.display_status === 4" type="info" size="small"> 已完成 </el-tag>
          <el-tag v-else-if="row.display_status === 3" type="warning" size="small"> 已取消 </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="220" fixed="right">
        <template #default="{ row }">
          <el-button
            v-if="row.display_status === 1"
            type="primary"
            size="small"
            link
            @click="showEditDialog(row)"
          >
            编辑
          </el-button>
          <el-button type="primary" size="small" link @click="showStudents(row)"> 学员 </el-button>
          <el-button
            v-if="row.display_status === 1"
            type="warning"
            size="small"
            link
            @click="handleCancel(row)"
          >
            取消
          </el-button>
          <el-button type="danger" size="small" link @click="handleDelete(row)"> 删除 </el-button>
        </template>
      </el-table-column>
    </el-table>

    <div v-if="viewMode === 'list'" class="pagination-wrapper">
      <el-pagination
        background
        layout="total, prev, pager, next"
        :total="total"
        :page-size="pageSize"
        :current-page="page"
        @current-change="handlePageChange"
      />
    </div>

    <!-- 日历视图：周历卡片 -->
    <div v-if="!loadError && viewMode === 'calendar'" class="calendar-view" v-loading="loading">
      <div class="calendar-toolbar">
        <div class="calendar-nav">
          <el-button size="small" @click="prevWeek">‹</el-button>
          <span class="calendar-week-label">{{ weekLabel }}</span>
          <el-button size="small" @click="nextWeek">›</el-button>
          <el-button size="small" link @click="goToday">本周</el-button>
        </div>
        <div class="calendar-legend">
          <span v-for="item in legendItems" :key="item.label" class="legend-item">
            <span class="legend-dot" :style="{ background: item.color }"></span>
            {{ item.label }}
          </span>
        </div>
      </div>

      <!-- 日历滚动容器：表头 sticky top + 时间轴 sticky left -->
      <div ref="calendarGridRef" class="calendar-scroll">
        <!-- 固定表头行 -->
        <div class="calendar-header">
          <div class="calendar-corner"></div>
          <div class="calendar-day-cols">
            <div
              v-for="(day, di) in weekDays"
              :key="di"
              class="calendar-day-head"
              :class="{ today: day.isToday }"
            >
              <div class="calendar-weekday">{{ day.weekday }}</div>
              <div class="calendar-date" :class="{ today: day.isToday }">{{ day.date }}</div>
            </div>
          </div>
        </div>

        <!-- 内容区：时间轴 + 7天 -->
        <div class="calendar-body">
          <div class="calendar-time-col">
            <div v-for="h in timeSlots" :key="h" class="calendar-hour">
              {{ h }}:00
            </div>
          </div>
          <div class="calendar-day-cols">
            <div
              v-for="(day, di) in weekDays"
              :key="di"
              class="calendar-day-col"
              :class="{ today: day.isToday }"
            >
              <div class="calendar-day-body">
                <div v-for="h in timeSlots" :key="h" class="calendar-hour-cell"></div>
                <el-tooltip
                  v-for="(item, ei) in eventsByDay[di]"
                  :key="ei"
                  placement="top"
                  :show-after="300"
                >
                  <template #content>
                    <div style="font-size: 12px; line-height: 1.6">
                      <div style="font-weight: 600; margin-bottom: 2px">{{ getCourseName(item.event.course_id) }}</div>
                      <div>{{ formatTime(item.event.start_at) }} – {{ formatTime(item.event.end_at) }}</div>
                      <div>{{ getTeacherName(item.event.teacher_id) }}<span v-if="item.event.classroom_id"> · {{ getClassroomName(item.event.classroom_id) }}</span></div>
                      <div>预约 {{ item.event.booked_count }}/{{ item.event.capacity }}</div>
                    </div>
                  </template>
                  <div
                    class="calendar-event"
                    :class="[eventStatusClass(item.event), { 'is-compact': item.totalTracks > 1 }]"
                    :style="eventStyle(item)"
                    @click="handleEventClick(item.event)"
                  >
                    <div class="calendar-event-time">{{ formatTime(item.event.start_at) }}–{{ formatTime(item.event.end_at) }}</div>
                    <div class="calendar-event-name">{{ getCourseName(item.event.course_id) }}</div>
                    <div v-if="item.totalTracks === 1" class="calendar-event-meta">
                      <span>{{ getTeacherName(item.event.teacher_id) }}</span>
                      <span v-if="item.event.classroom_id">· {{ getClassroomName(item.event.classroom_id) }}</span>
                    </div>
                    <div v-if="item.totalTracks === 1" class="calendar-event-foot">
                      <div class="calendar-event-bar">
                        <div
                          class="calendar-event-bar-fill"
                          :style="{
                            width:
                              item.event.capacity > 0
                                ? Math.min(100, Math.round((item.event.booked_count / item.event.capacity) * 100)) + '%'
                                : '0%',
                            background: item.event.booked_count >= item.event.capacity ? '#d4847a' : '#c9a66b',
                          }"
                        ></div>
                      </div>
                      <span class="calendar-event-count">{{ item.event.booked_count }}/{{ item.event.capacity }}</span>
                    </div>
                    <span v-if="item.event.booked_count >= item.event.capacity" class="calendar-event-full">满</span>
                  </div>
                </el-tooltip>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div v-if="calendarEvents.length === 0" class="calendar-empty">本周暂无排期</div>
    </div>

    <el-dialog
      v-model="dialogVisible"
      :title="isEdit ? '编辑' : '新增'"
      width="650px"
      destroy-on-close
    >
      <div v-if="!isEdit" style="margin-bottom: 16px">
        <el-radio-group v-model="scheduleMode">
          <el-radio label="single"> 单条排期 </el-radio>
          <el-radio label="batch"> 批量排期 </el-radio>
        </el-radio-group>
      </div>

      <!-- 单条排期表单 -->
      <el-form
        v-if="isEdit || scheduleMode === 'single'"
        ref="formRef"
        :model="form"
        label-width="100px"
        :rules="rules"
      >
        <el-form-item label="课程" prop="course_id">
          <el-select
            v-model="form.course_id"
            placeholder="请选择课程"
            style="width: 100%"
            @change="onCourseChange"
          >
            <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="教师" prop="teacher_id">
          <el-select v-model="form.teacher_id" placeholder="请选择教师" style="width: 100%">
            <el-option
              v-for="t in teachers"
              :key="t.id"
              :label="t.nickname || t.phone"
              :value="t.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="教室" prop="classroom_id">
          <el-select v-model="form.classroom_id" placeholder="请选择教室" style="width: 100%">
            <el-option v-for="r in classrooms" :key="r.id" :label="r.name" :value="r.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="日期" prop="start_date">
          <div style="display: flex; align-items: center; gap: 8px; width: 100%">
            <el-date-picker
              v-model="form.start_date"
              type="date"
              placeholder="选择日期"
              style="flex: 1"
              :disabled-date="disabledSingleDate"
              @change="updateSingleEndTime"
            />
            <el-tooltip
              v-if="!isEdit"
              content="勾选后可选择过去日期，用于补录历史课程数据"
              placement="top"
            >
              <el-checkbox v-model="allowPastDate" style="white-space: nowrap">
                补录历史排期
              </el-checkbox>
            </el-tooltip>
          </div>
        </el-form-item>
        <el-form-item label="开始时间" prop="start_time">
          <el-time-picker
            v-model="form.start_time"
            placeholder="选择开始时间"
            style="width: 100%"
            format="HH:mm"
            @change="updateSingleEndTime"
          />
        </el-form-item>
        <el-form-item label="结束时间">
          <el-time-picker
            v-model="form.end_time"
            placeholder="根据开始时间和时长自动计算"
            style="width: 100%"
            format="HH:mm"
            disabled
          />
        </el-form-item>
        <el-form-item label="容量" prop="capacity">
          <el-input-number v-model="form.capacity" :min="1" :max="200" style="width: 100%" />
        </el-form-item>
        <el-form-item label="预告内容">
          <el-input
            v-model="form.preview_content"
            type="textarea"
            :rows="3"
            placeholder="选填，如：看视频《爵士基础教学第3集》、复习上节课内容等"
          />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="form.notes" type="textarea" :rows="2" placeholder="选填" />
        </el-form-item>
      </el-form>

      <!-- 批量排期表单 -->
      <el-form
        v-if="scheduleMode === 'batch'"
        ref="batchFormRef"
        :model="batchForm"
        label-width="100px"
        :rules="batchRules"
      >
        <el-form-item label="课程" prop="course_id">
          <el-select
            v-model="batchForm.course_id"
            placeholder="请选择课程"
            style="width: 100%"
            @change="onBatchCourseChange"
          >
            <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="教师" prop="teacher_id">
          <el-select v-model="batchForm.teacher_id" placeholder="请选择教师" style="width: 100%">
            <el-option
              v-for="t in teachers"
              :key="t.id"
              :label="t.nickname || t.phone"
              :value="t.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="教室" prop="classroom_id">
          <el-select v-model="batchForm.classroom_id" placeholder="请选择教室" style="width: 100%">
            <el-option v-for="r in classrooms" :key="r.id" :label="r.name" :value="r.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="日期范围" prop="dateRange">
          <div style="display: flex; align-items: center; gap: 8px; width: 100%">
            <el-date-picker
              v-model="batchForm.dateRange"
              type="daterange"
              range-separator="至"
              start-placeholder="开始日期"
              end-placeholder="结束日期"
              style="flex: 1"
              :disabled-date="disabledBatchDate"
            />
            <el-tooltip content="勾选后可选择过去日期，用于补录历史课程数据" placement="top">
              <el-checkbox v-model="allowPastDate" style="white-space: nowrap">
                补录历史排期
              </el-checkbox>
            </el-tooltip>
          </div>
        </el-form-item>
        <el-form-item label="重复模式" prop="weekdays">
          <el-checkbox-group v-model="batchForm.weekdays">
            <el-checkbox label="1"> 周一 </el-checkbox>
            <el-checkbox label="2"> 周二 </el-checkbox>
            <el-checkbox label="3"> 周三 </el-checkbox>
            <el-checkbox label="4"> 周四 </el-checkbox>
            <el-checkbox label="5"> 周五 </el-checkbox>
            <el-checkbox label="6"> 周六 </el-checkbox>
            <el-checkbox label="0"> 周日 </el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item label="开始时间" prop="startTime">
          <el-time-picker
            v-model="batchForm.startTime"
            placeholder="选择开始时间"
            style="width: 100%"
            format="HH:mm"
            @change="updateBatchEndTime"
          />
        </el-form-item>
        <el-form-item label="结束时间">
          <el-time-picker
            v-model="batchForm.endTime"
            placeholder="根据开始时间和时长自动计算"
            style="width: 100%"
            format="HH:mm"
            disabled
          />
        </el-form-item>
        <el-form-item label="容量" prop="capacity">
          <el-input-number v-model="batchForm.capacity" :min="1" :max="200" style="width: 100%" />
        </el-form-item>
        <el-form-item label="预告内容">
          <el-input
            v-model="batchForm.preview_content"
            type="textarea"
            :rows="3"
            placeholder="选填，如：看视频《爵士基础教学第3集》、复习上节课内容等"
          />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="batchForm.notes" type="textarea" :rows="2" placeholder="选填" />
        </el-form-item>
      </el-form>

      <!-- 批量排期预览 -->
      <div v-if="scheduleMode === 'batch' && batchPreview.length > 0" style="margin-top: 20px">
        <div
          style="
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 12px;
          "
        >
          <span style="font-weight: 600">排期预览（共 {{ batchPreview.length }} 条）</span>
          <el-button size="small" @click="batchPreview = []"> 清空 </el-button>
        </div>
        <el-table :data="batchPreview" size="small" style="width: 100%">
          <el-table-column prop="date" label="日期" width="100" show-overflow-tooltip />
          <el-table-column prop="time" label="时间" width="140" show-overflow-tooltip />
          <el-table-column prop="teacher" label="教师" width="100" show-overflow-tooltip />
          <el-table-column prop="classroom" label="教室" width="100" show-overflow-tooltip />
        </el-table>
      </div>

      <template #footer>
        <el-button @click="dialogVisible = false"> 取消 </el-button>
        <template v-if="isEdit || scheduleMode === 'single'">
          <el-button type="primary" :loading="submitting" @click="handleSingleSubmit">
            确定
          </el-button>
        </template>
        <template v-else>
          <el-button v-if="batchPreview.length === 0" type="info" @click="generatePreview">
            生成预览
          </el-button>
          <el-button v-else type="primary" :loading="batchSubmitting" @click="handleBatchSubmit">
            确认创建
          </el-button>
        </template>
      </template>
    </el-dialog>

    <el-dialog v-model="studentDialogVisible" title="学员" width="500px" destroy-on-close>
      <el-table
        v-loading="studentLoading"
        :data="studentList"
        stripe
        size="small"
        style="width: 100%"
      >
        <el-table-column label="学员" width="180" show-overflow-tooltip>
          <template #default="{ row }">
            {{ row.student_nickname || `学员#${row.student_id}` }}
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag v-if="row.status === 1" type="success" size="small"> 已预约 </el-tag>
            <el-tag v-else-if="row.status === 2" type="danger" size="small"> 已取消 </el-tag>
            <el-tag v-else-if="row.status === 3" type="warning" size="small"> 已签到 </el-tag>
            <el-tag v-else-if="row.status === 4" type="info" size="small"> 已完成 </el-tag>
            <el-tag v-else-if="row.status === 5" type="info" size="small"> 未到场 </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="预约时间" width="160" show-overflow-tooltip>
          <template #default="{ row }">
            {{ formatTime(row.booked_at) }}
          </template>
        </el-table-column>
      </el-table>
      <template #footer>
        <el-button @click="studentDialogVisible = false"> 关闭 </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="cancelVisible" title="取消" width="500px" destroy-on-close>
      <el-alert
        v-if="cancelTarget && cancelTarget.booked_count > 0"
        type="warning"
        :closable="false"
        show-icon
        style="margin-bottom: 16px"
      >
        <template #title> 该排期已有 {{ cancelTarget.booked_count }} 名学员预约 </template>
        <div>
          <p style="margin: 8px 0">取消后将:</p>
          <ul style="margin: 0; padding-left: 20px">
            <li>自动取消所有学员的预约</li>
            <li>课时将退还至学员会员卡</li>
            <li>发送取消通知给所有学员</li>
          </ul>
        </div>
      </el-alert>

      <el-form :model="cancelForm" label-width="100px">
        <el-form-item label="取消原因" required>
          <el-select v-model="cancelForm.reason" placeholder="请选择取消原因" style="width: 100%">
            <el-option label="老师临时有事" value="老师临时有事" />
            <el-option label="教室不可用" value="教室不可用" />
            <el-option label="天气原因" value="天气原因" />
            <el-option label="其他" value="其他" />
          </el-select>
        </el-form-item>

        <el-form-item v-if="cancelForm.reason === '其他'" label="详细说明">
          <el-input
            v-model="cancelForm.detail"
            type="textarea"
            :rows="3"
            placeholder="请输入详细取消原因"
          />
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="cancelVisible = false"> 取消 </el-button>
        <el-button type="primary" :loading="cancelling" @click="confirmCancel"> 确认 </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import {
  bookingApi,
  classroomApi,
  courseApi,
  scheduleApi,
  userApi,
  type Schedule,
} from '@dance-saas/api-client'
import { Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { registerNotifyRefresh } from '@/utils/notify-sync'

const loading = ref(false)
const loadError = ref('')
const submitting = ref(false)
const batchDeleting = ref(false)
const schedules = ref<Schedule[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(10)
const dateRange = ref<any[]>([])
const teacherFilter = ref<number | null>(null)
const courseNameFilter = ref('')
const statusFilter = ref<string | null>(null)
const selectedRows = ref<Schedule[]>([])

// 视图模式：list / calendar
const viewMode = ref<'list' | 'calendar'>('list')
const calendarGridRef = ref<HTMLElement | null>(null)

// 周历：当前周的周一（00:00:00）
const weekStart = ref<Date>(getMondayOfWeek(new Date()))

function getMondayOfWeek(d: Date): Date {
  const date = new Date(d)
  date.setHours(0, 0, 0, 0)
  const day = date.getDay() // 0=Sun ... 6=Sat
  const diff = day === 0 ? -6 : 1 - day // 周一为一周起点
  date.setDate(date.getDate() + diff)
  return date
}

const WEEKDAY_LABELS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']

const weekDays = computed(() => {
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  return Array.from({ length: 7 }, (_, i) => {
    const d = new Date(weekStart.value)
    d.setDate(d.getDate() + i)
    return {
      date: `${d.getMonth() + 1}/${d.getDate()}`,
      weekday: WEEKDAY_LABELS[i],
      isToday: d.getTime() === today.getTime(),
      ts: d.getTime(),
    }
  })
})

const weekLabel = computed(() => {
  const start = weekStart.value
  const end = new Date(start)
  end.setDate(end.getDate() + 6)
  return `${start.getMonth() + 1}月${start.getDate()}日 — ${end.getMonth() + 1}月${end.getDate()}日`
})

// 时间轴：09:00 - 21:00（每小时一格，共 12 格）
const CAL_START_HOUR = 9
const CAL_END_HOUR = 21
const timeSlots = computed(() =>
  Array.from({ length: CAL_END_HOUR - CAL_START_HOUR }, (_, i) => CAL_START_HOUR + i)
)

// 当前周的排期（按 weekStart 过滤）
const calendarEvents = computed(() => {
  const startTs = weekStart.value.getTime()
  const endTs = startTs + 7 * 86400000
  return schedules.value.filter(s => {
    const ts = new Date(s.start_at).getTime()
    return ts >= startTs && ts < endTs
  })
})

// 按星期几分组，并对同一天内时间重叠的事件分轨（track），避免重叠挤压
interface TrackedEvent {
  event: Schedule
  track: number
  totalTracks: number
}

const eventsByDay = computed<TrackedEvent[][]>(() => {
  const groups: TrackedEvent[][] = [[], [], [], [], [], [], []]
  for (const ev of calendarEvents.value) {
    const d = new Date(ev.start_at)
    let dayIdx = d.getDay() - 1 // 周一=0
    if (dayIdx < 0) dayIdx = 6 // 周日=6
    groups[dayIdx].push({ event: ev, track: 0, totalTracks: 1 })
  }

  // 每天内：按开始时间排序，贪心分轨
  for (const day of groups) {
    day.sort((a, b) => +new Date(a.event.start_at) - +new Date(b.event.start_at))
    // 每个 track 记录该轨最后一个事件的结束时间
    const trackEnds: number[] = []
    for (const item of day) {
      const start = +new Date(item.event.start_at)
      // 找第一个结束时间 <= 当前开始的 track
      let placed = -1
      for (let i = 0; i < trackEnds.length; i++) {
        if (trackEnds[i] <= start) {
          placed = i
          break
        }
      }
      if (placed >= 0) {
        item.track = placed
        trackEnds[placed] = +new Date(item.event.end_at)
      } else {
        item.track = trackEnds.length
        trackEnds.push(+new Date(item.event.end_at))
      }
    }
    const total = trackEnds.length
    for (const item of day) item.totalTracks = total
  }
  return groups
})

// 课程颜色映射（按 course_id 取模）
const COURSE_COLORS = ['#c9a66b', '#7cb986', '#d4a76a', '#736b60', '#d4847a', '#8a7db8']
function courseColor(courseId: number) {
  return COURSE_COLORS[courseId % COURSE_COLORS.length]
}

const legendItems = computed(() => {
  const seen = new Set<number>()
  const items: { label: string; color: string }[] = []
  for (const ev of calendarEvents.value) {
    if (!seen.has(ev.course_id)) {
      seen.add(ev.course_id)
      items.push({ label: getCourseName(ev.course_id), color: courseColor(ev.course_id) })
    }
  }
  return items
})

// 事件在日历中的样式：top + height + 分轨 left/width
const HOUR_HEIGHT = 60 // px
function eventStyle(item: TrackedEvent) {
  const { event: ev, track, totalTracks } = item
  const start = new Date(ev.start_at)
  const end = new Date(ev.end_at)
  const startMin = start.getHours() * 60 + start.getMinutes()
  const endMin = end.getHours() * 60 + end.getMinutes()
  const offsetMin = startMin - CAL_START_HOUR * 60
  const top = (offsetMin / 60) * HOUR_HEIGHT
  const height = Math.max(40, ((endMin - startMin) / 60) * HOUR_HEIGHT - 4)
  // 分轨：同一天重叠的事件并排显示，各占 1/n 宽度
  const colWidth = 100 / totalTracks
  const left = track * colWidth
  return {
    top: `${top}px`,
    height: `${height}px`,
    left: `calc(${left}% + 4px)`,
    width: `calc(${colWidth}% - 8px)`,
    borderLeftColor: courseColor(ev.course_id),
  }
}

function eventStatusClass(ev: Schedule) {
  if (ev.display_status === 3) return 'is-cancelled'
  if (ev.display_status === 4) return 'is-finished'
  if (ev.display_status === 2) return 'is-ongoing'
  return ''
}

function prevWeek() {
  const d = new Date(weekStart.value)
  d.setDate(d.getDate() - 7)
  weekStart.value = d
}
function nextWeek() {
  const d = new Date(weekStart.value)
  d.setDate(d.getDate() + 7)
  weekStart.value = d
}
function goToday() {
  weekStart.value = getMondayOfWeek(new Date())
}

function handleEventClick(ev: Schedule) {
  // 日历视图点击事件：打开学员列表（同列表页"学员"按钮）
  showStudents(ev)
}

// 视图切换 / 周切换时重新拉取对应范围的排期
watch(
  () => [viewMode.value, weekStart.value] as const,
  () => {
    if (viewMode.value === 'calendar') {
      const start = weekStart.value
      const end = new Date(start)
      end.setDate(end.getDate() + 6)
      dateRange.value = [start, end]
      pageSize.value = 200
      page.value = 1
      fetchSchedules()
    } else {
      dateRange.value = []
      pageSize.value = 10
      page.value = 1
      fetchSchedules()
    }
  }
)

// 日历数据加载后，自动滚动到第一个排期的时间位置（避免用户只看到顶部空白）
watch(
  () => calendarEvents.value.length,
  () => {
    if (viewMode.value !== 'calendar' || calendarEvents.value.length === 0) return
    nextTick(() => {
      const grid = calendarGridRef.value
      if (!grid) return
      // 找到本周最早排期的开始小时，计算应滚动到的 top
      let earliestMin = Infinity
      for (const ev of calendarEvents.value) {
        const start = new Date(ev.start_at)
        const m = start.getHours() * 60 + start.getMinutes()
        if (m < earliestMin) earliestMin = m
      }
      if (earliestMin === Infinity) return
      const offsetMin = earliestMin - CAL_START_HOUR * 60
      // 让最早排期出现在日历可视区上部（约 25% 处）
      const viewportH = grid.clientHeight
      const eventTop = (offsetMin / 60) * HOUR_HEIGHT
      const targetTop = Math.max(0, eventTop - viewportH * 0.15)
      grid.scrollTo({ top: targetTop, behavior: 'auto' })
    })
  }
)

const courses = ref<{ id: number; name: string; duration_minutes: number }[]>([])
const teachers = ref<{ id: number; nickname: string | null; phone: string }[]>([])
const classrooms = ref<{ id: number; name: string }[]>([])

const courseMap = ref<Record<number, string>>({})
const courseDurationMap = ref<Record<number, number>>({})
const teacherMap = ref<Record<number, string>>({})
const classroomMap = ref<Record<number, string>>({})

function getCourseName(id: number) {
  return courseMap.value[id] || `课程#${id}`
}
function getCourseDuration(id: number) {
  return courseDurationMap.value[id] || 0
}
function getTeacherName(id: number) {
  return teacherMap.value[id] || `教师#${id}`
}
function getClassroomName(id: number | null) {
  return id ? classroomMap.value[id] || `教室#${id}` : '-'
}

function formatDateTime(date: Date, timeStr: string): string {
  const y = date.getFullYear()
  const m = String(date.getMonth() + 1).padStart(2, '0')
  const d = String(date.getDate()).padStart(2, '0')
  return `${y}-${m}-${d} ${timeStr}`
}

function disabledSingleDate(time: Date) {
  if (allowPastDate.value) return false
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  return time.getTime() < today.getTime()
}

function disabledBatchDate(time: Date) {
  if (allowPastDate.value) return false
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  return time.getTime() < today.getTime()
}

function formatDate(iso: string) {
  return iso?.slice(0, 10) || ''
}
function formatTime(iso: string) {
  return iso
    ? new Date(iso).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
    : ''
}

async function fetchLookups() {
  try {
    const [cCourses, cClassrooms, cUsers] = await Promise.all([
      courseApi.list({ page_size: 100 }),
      classroomApi.list({ page_size: 100 }),
      userApi.list({ page_size: 100, role_code: 'teacher' }),
    ])
    courses.value = cCourses.data.items
    classrooms.value = cClassrooms.data.items
    teachers.value = cUsers.data.items

    courseMap.value = {}
    courseDurationMap.value = {}
    for (const c of courses.value) {
      courseMap.value[c.id] = c.name
      courseDurationMap.value[c.id] = c.duration_minutes
    }
    classroomMap.value = {}
    for (const r of classrooms.value) classroomMap.value[r.id] = r.name
    teacherMap.value = {}
    for (const t of teachers.value) teacherMap.value[t.id] = t.nickname || t.phone
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.msg || '加载课程/教室/教师数据失败')
  }
}

async function fetchSchedules() {
  loading.value = true
  loadError.value = ''
  try {
    const params: any = { page: page.value, page_size: pageSize.value }
    if (teacherFilter.value) {
      params.teacher_id = teacherFilter.value
    }
    if (courseNameFilter.value) {
      params.course_name = courseNameFilter.value
    }
    if (statusFilter.value === 'pending') {
      params.display_status = 1
    } else if (statusFilter.value === 'ongoing') {
      params.display_status = 2
    } else if (statusFilter.value === 'cancelled') {
      params.display_status = 3
    } else if (statusFilter.value === 'finished') {
      params.display_status = 4
    }
    if (dateRange.value && dateRange.value.length === 2) {
      params.start_from = formatDateTime(dateRange.value[0], '00:00:00')
      params.start_to = formatDateTime(dateRange.value[1], '23:59:59')
    }
    const res = await scheduleApi.list(params)
    schedules.value = res.data.items
    total.value = res.data.total
  } catch (e: any) {
    loadError.value = e?.response?.data?.msg || '加载排期列表失败'
    ElMessage.error(loadError.value)
  } finally {
    loading.value = false
  }
}

function handleSearch() {
  page.value = 1
  fetchSchedules()
}

function handlePageChange(p: number) {
  page.value = p
  fetchSchedules()
}

const dialogVisible = ref(false)
const isEdit = ref(false)
const scheduleMode = ref<'single' | 'batch'>('single')
const allowPastDate = ref(false)
const formRef = ref()
const form = ref({
  id: 0,
  course_id: null as number | null,
  teacher_id: null as number | null,
  classroom_id: null as number | null,
  start_date: null as Date | null,
  start_time: null as Date | null,
  end_time: null as Date | null,
  capacity: 20,
  preview_content: '',
  notes: '',
})

const rules = {
  course_id: [{ required: true, message: '请选择课程', trigger: 'change' }],
  teacher_id: [{ required: true, message: '请选择教师', trigger: 'change' }],
  classroom_id: [{ required: true, message: '请选择教室', trigger: 'change' }],
  start_date: [{ required: true, message: '请选择日期', trigger: 'change' }],
  start_time: [{ required: true, message: '请选择开始时间', trigger: 'change' }],
  capacity: [{ required: true, message: '请输入容量', trigger: 'blur' }],
}

function showCreateDialog() {
  isEdit.value = false
  scheduleMode.value = 'single'
  allowPastDate.value = false
  form.value = {
    id: 0,
    course_id: null,
    teacher_id: null,
    classroom_id: null,
    start_date: null,
    start_time: null,
    end_time: null,
    capacity: 20,
    preview_content: '',
    notes: '',
  }
  resetBatchForm()
  dialogVisible.value = true
  nextTick(() => {
    formRef.value?.clearValidate()
    batchFormRef.value?.clearValidate()
  })
}

function showEditDialog(row: Schedule) {
  isEdit.value = true
  scheduleMode.value = 'single'
  const startAt = new Date(row.start_at)
  const endAt = new Date(row.end_at)
  form.value = {
    id: row.id,
    course_id: row.course_id,
    teacher_id: row.teacher_id,
    classroom_id: row.classroom_id,
    start_date: new Date(startAt.toDateString()),
    start_time: startAt,
    end_time: endAt,
    capacity: row.capacity,
    preview_content: row.preview_content || '',
    notes: row.notes || '',
  }
  dialogVisible.value = true
  formRef.value?.clearValidate()
}

function onCourseChange() {
  updateSingleEndTime()
}

function updateSingleEndTime() {
  console.log('updateSingleEndTime called', {
    course_id: form.value.course_id,
    start_date: form.value.start_date,
    start_time: form.value.start_time,
    duration: form.value.course_id ? getCourseDuration(form.value.course_id) : 'N/A',
  })

  if (!form.value.course_id) {
    console.log('No course selected')
    return
  }

  if (!form.value.start_date) {
    console.log('No start date selected')
    return
  }

  if (!form.value.start_time) {
    console.log('No start time selected')
    return
  }

  const duration = getCourseDuration(form.value.course_id)
  if (duration <= 0) {
    console.warn('Course duration is 0 or invalid')
    return
  }

  // 处理日期可能是字符串的情况
  const startDate =
    typeof form.value.start_date === 'string'
      ? new Date(form.value.start_date)
      : form.value.start_date

  // 处理时间
  let hours = 0,
    minutes = 0
  if (form.value.start_time instanceof Date) {
    hours = form.value.start_time.getHours()
    minutes = form.value.start_time.getMinutes()
  }

  const startAt = new Date(startDate)
  startAt.setHours(hours, minutes, 0, 0)
  const endAt = new Date(startAt.getTime() + duration * 60000)

  console.log('Calculated end time:', endAt)
  form.value.end_time = endAt
}

async function handleSingleSubmit() {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return

  if (!isEdit.value && !allowPastDate.value) {
    const selectedDate = new Date(form.value.start_date!)
    const today = new Date()
    today.setHours(0, 0, 0, 0)

    if (selectedDate < today) {
      ElMessage.error('不能选择过去的日期创建排期，如需补录历史排期请勾选"补录历史排期"')
      return
    }

    const startAt = new Date(form.value.start_date!)
    startAt.setHours(form.value.start_time!.getHours(), form.value.start_time!.getMinutes(), 0, 0)

    if (startAt < new Date()) {
      ElMessage.error('不能选择过去的时间创建排期，如需补录历史排期请勾选"补录历史排期"')
      return
    }
  }

  // 验证课程时长
  if (
    form.value.course_id &&
    form.value.start_date &&
    form.value.start_time &&
    form.value.end_time
  ) {
    const startAt = new Date(form.value.start_date!)
    startAt.setHours(form.value.start_time!.getHours(), form.value.start_time!.getMinutes(), 0, 0)
    const endAt = new Date(form.value.start_date!)
    endAt.setHours(form.value.end_time!.getHours(), form.value.end_time!.getMinutes(), 0, 0)

    const courseDuration = getCourseDuration(form.value.course_id)
    const scheduleDuration = Math.round((endAt.getTime() - startAt.getTime()) / 60000)

    if (courseDuration !== scheduleDuration) {
      ElMessage.error(
        `排期时长(${scheduleDuration}分钟)与课程时长(${courseDuration}分钟)不匹配，请调整结束时间`
      )
      return
    }
  }

  submitting.value = true
  try {
    const startAt = new Date(form.value.start_date!)
    startAt.setHours(form.value.start_time!.getHours(), form.value.start_time!.getMinutes(), 0, 0)
    const endAt = new Date(form.value.start_date!)
    endAt.setHours(form.value.end_time!.getHours(), form.value.end_time!.getMinutes(), 0, 0)

    const payload: any = {
      course_id: form.value.course_id,
      teacher_id: form.value.teacher_id,
      classroom_id: form.value.classroom_id || undefined,
      start_at: startAt.toISOString(),
      end_at: endAt.toISOString(),
      capacity: form.value.capacity,
      preview_content: form.value.preview_content || undefined,
      notes: form.value.notes || undefined,
    }
    if (isEdit.value) {
      await scheduleApi.update(form.value.id, payload)
      ElMessage.success('排期更新成功')
    } else {
      await scheduleApi.create(payload)
      ElMessage.success('排期创建成功')
    }
    dialogVisible.value = false
    fetchSchedules()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.msg || '操作失败')
  } finally {
    submitting.value = false
  }
}

const cancelVisible = ref(false)
const cancelling = ref(false)
const cancelTarget = ref<Schedule | null>(null)
const cancelForm = ref({
  reason: '',
  detail: '',
})

function handleCancel(row: Schedule) {
  cancelTarget.value = row
  cancelForm.value = { reason: '', detail: '' }
  cancelVisible.value = true
}

async function confirmCancel() {
  if (!cancelForm.value.reason) {
    ElMessage.warning('请选择取消原因')
    return
  }

  const reason =
    cancelForm.value.reason === '其他' ? cancelForm.value.detail : cancelForm.value.reason

  if (!reason) {
    ElMessage.warning('请输入详细取消原因')
    return
  }

  cancelling.value = true
  try {
    const res = await scheduleApi.cancel(cancelTarget.value!.id, { cancel_reason: reason })
    const result = res.data

    if (result.total_bookings > 0) {
      ElMessage.success(
        `排期已取消，已处理 ${result.success_count}/${result.total_bookings} 个学员预约，课时已退还`
      )
    } else {
      ElMessage.success('排期已取消')
    }

    cancelVisible.value = false
    fetchSchedules()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.msg || '取消失败')
  } finally {
    cancelling.value = false
  }
}

async function handleDelete(row: Schedule) {
  try {
    const courseName = getCourseName(row.course_id)
    const dateStr = formatDate(row.start_at)
    const timeStr = formatTime(row.start_at)

    await ElMessageBox.confirm(
      `确定要删除「${courseName} ${dateStr} ${timeStr}」吗？删除后将无法恢复！`,
      '删除确认',
      { type: 'warning' }
    )
    await scheduleApi.delete(row.id)
    ElMessage.success('排期已删除')
    fetchSchedules()
  } catch (e: any) {
    if (e !== 'cancel') {
      ElMessage.error(e?.response?.data?.msg || '删除失败')
    }
  }
}

function handleSelectionChange(rows: Schedule[]) {
  selectedRows.value = rows
}

async function handleBatchDelete() {
  if (selectedRows.value.length === 0) {
    ElMessage.warning('请选择要删除的排期')
    return
  }

  const selectedCount = selectedRows.value.length
  // 仅检查待上课状态的排期是否有学员预约
  const hasBookedNormalRows = selectedRows.value.filter(r => r.status === 1 && r.booked_count > 0)

  if (hasBookedNormalRows.length > 0) {
    ElMessage.warning(
      `选中的 ${selectedCount} 个排期中，有 ${hasBookedNormalRows.length} 个待上课排期已有学员预约，请先取消排期后再删除`
    )
    return
  }

  try {
    await ElMessageBox.confirm(
      `确定要批量删除选中的 ${selectedCount} 个排期吗？删除后将无法恢复！`,
      '批量删除',
      { type: 'warning' }
    )
  } catch {
    return
  }

  batchDeleting.value = true
  try {
    const ids = selectedRows.value.map(r => r.id)
    const res = await scheduleApi.batchDelete(ids)
    const result = res.data

    if (result.failed_count > 0) {
      ElMessage.warning(
        `批量删除完成：成功 ${result.success_count} 个，失败 ${result.failed_count} 个`
      )
      if (result.errors && result.errors.length > 0) {
        console.error('删除失败详情:', result.errors)
      }
    } else {
      ElMessage.success(`成功删除 ${result.success_count} 个排期`)
    }

    selectedRows.value = []
    fetchSchedules()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.msg || '批量删除失败')
  } finally {
    batchDeleting.value = false
  }
}

const studentDialogVisible = ref(false)
const studentLoading = ref(false)
const studentList = ref<any[]>([])

async function showStudents(row: Schedule) {
  studentDialogVisible.value = true
  studentLoading.value = true
  try {
    const res = await bookingApi.list({ schedule_id: row.id, page_size: 100 })
    studentList.value = res.data.items
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.msg || '加载学员列表失败')
  } finally {
    studentLoading.value = false
  }
}

const batchSubmitting = ref(false)
const batchFormRef = ref()
const batchForm = ref({
  course_id: null as number | null,
  dateRange: [] as Date[],
  weekdays: [] as string[],
  startTime: null as Date | null,
  endTime: null as Date | null,
  teacher_id: null as number | null,
  classroom_id: null as number | null,
  capacity: 20,
  preview_content: '',
  notes: '',
})

/** 重置批量排期表单：弹窗 destroy-on-close 只销毁 DOM，不会清空 ref 中的表单数据 */
function resetBatchForm() {
  batchForm.value = {
    course_id: null,
    dateRange: [],
    weekdays: [],
    startTime: null,
    endTime: null,
    teacher_id: null,
    classroom_id: null,
    capacity: 20,
    preview_content: '',
    notes: '',
  }
  batchPreview.value = []
}

const batchRules = {
  course_id: [{ required: true, message: '请选择课程', trigger: 'change' }],
  dateRange: [{ required: true, message: '请选择日期范围', trigger: 'change' }],
  weekdays: [{ required: true, message: '请选择重复日期', trigger: 'change' }],
  startTime: [{ required: true, message: '请选择开始时间', trigger: 'change' }],
  teacher_id: [{ required: true, message: '请选择教师', trigger: 'change' }],
  classroom_id: [{ required: true, message: '请选择教室', trigger: 'change' }],
  capacity: [{ required: true, message: '请输入容量', trigger: 'blur' }],
}

const batchPreview = ref<
  {
    date: string
    time: string
    teacher: string
    classroom: string
    start_at: string
    end_at: string
  }[]
>([])

const batchEndTime = ref('')

function onBatchCourseChange() {
  updateBatchEndTime()
}

function updateBatchEndTime() {
  if (batchForm.value.course_id && batchForm.value.startTime) {
    const duration = getCourseDuration(batchForm.value.course_id)
    const endTime = new Date(batchForm.value.startTime.getTime() + duration * 60000)
    batchForm.value.endTime = endTime
  }
}

async function generatePreview(silent = false) {
  const valid = await batchFormRef.value?.validate().catch(() => false)
  if (!valid) {
    if (!silent) ElMessage.error('请填写完整信息')
    return
  }

  const { course_id, dateRange, weekdays, startTime, teacher_id, classroom_id, capacity } =
    batchForm.value

  if (
    !course_id ||
    !dateRange ||
    dateRange.length !== 2 ||
    !weekdays.length ||
    !startTime ||
    !teacher_id
  ) {
    if (!silent) ElMessage.error('请填写完整信息')
    return
  }

  const duration = getCourseDuration(course_id)
  const startDate = dateRange[0]
  const endDate = dateRange[1]
  const now = allowPastDate.value ? new Date(0) : new Date()

  const previews: typeof batchPreview.value = []

  const currentDate = new Date(startDate)
  while (currentDate <= endDate) {
    const dayOfWeek = currentDate.getDay().toString()
    if (weekdays.includes(dayOfWeek)) {
      const startAt = new Date(currentDate)
      startAt.setHours(startTime.getHours(), startTime.getMinutes(), 0, 0)
      const endAt = new Date(startAt.getTime() + duration * 60000)

      if (startAt >= now) {
        previews.push({
          date: currentDate.toLocaleDateString('zh-CN'),
          time: `${startAt.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })} - ${endAt.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}`,
          teacher: getTeacherName(teacher_id),
          classroom: getClassroomName(classroom_id),
          start_at: startAt.toISOString(),
          end_at: endAt.toISOString(),
        })
      }
    }
    currentDate.setDate(currentDate.getDate() + 1)
  }

  if (previews.length === 0) {
    if (!silent) ElMessage.warning('在指定日期范围内没有符合条件的日期')
    batchPreview.value = []
    return
  }

  batchPreview.value = previews
}

/** 生成预览后，表单关键字段变化时自动刷新预览 */
let previewRefreshTimer: ReturnType<typeof setTimeout> | null = null
watch(
  () => [
    batchForm.value.course_id,
    batchForm.value.dateRange?.[0]?.getTime(),
    batchForm.value.dateRange?.[1]?.getTime(),
    batchForm.value.weekdays.join(','),
    batchForm.value.startTime?.getTime(),
    batchForm.value.teacher_id,
    batchForm.value.classroom_id,
    batchForm.value.capacity,
  ],
  () => {
    if (batchPreview.value.length === 0) return
    if (previewRefreshTimer) clearTimeout(previewRefreshTimer)
    previewRefreshTimer = setTimeout(() => {
      generatePreview(true)
    }, 300)
  }
)

async function handleBatchSubmit() {
  if (batchPreview.value.length === 0) {
    ElMessage.error('请先生成排期预览')
    return
  }

  batchSubmitting.value = true
  try {
    const items = batchPreview.value.map(p => ({
      course_id: batchForm.value.course_id!,
      teacher_id: batchForm.value.teacher_id!,
      classroom_id: batchForm.value.classroom_id || undefined,
      start_at: p.start_at,
      end_at: p.end_at,
      capacity: batchForm.value.capacity,
      preview_content: batchForm.value.preview_content || undefined,
      notes: batchForm.value.notes || undefined,
    }))

    await scheduleApi.batchCreate(items)
    ElMessage.success(`成功创建 ${batchPreview.value.length} 个排期`)
    dialogVisible.value = false
    batchPreview.value = []
    fetchSchedules()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.msg || '批量创建失败')
  } finally {
    batchSubmitting.value = false
  }
}

let unregisterNotifyRefresh: (() => void) | null = null

onMounted(() => {
  fetchLookups()
  fetchSchedules()
  // 本页可见时，实时推送事件触发既有的排期列表刷新
  unregisterNotifyRefresh = registerNotifyRefresh('schedules', fetchSchedules)
})

onUnmounted(() => {
  unregisterNotifyRefresh?.()
  unregisterNotifyRefresh = null
})
</script>

<style scoped>
.filter-bar {
  display: flex;
  gap: 12px;
  margin-bottom: 16px;
  align-items: center;
  flex-wrap: wrap;
}

.search-icon:hover {
  color: var(--el-color-primary);
}

.filter-bar :deep(.el-date-editor--daterange) {
  width: 240px !important;
  max-width: 240px !important;
}

.filter-bar :deep(.el-date-editor--daterange .el-range-input) {
  width: 60px !important;
  min-width: 60px !important;
}

.filter-bar :deep(.el-date-editor--daterange .el-range-separator) {
  width: 16px !important;
  padding: 0 2px !important;
}

.list-error-block {
  padding: 40px 0;
  background: var(--card);
  border-radius: 12px;
  border: 1px solid var(--line);
}

/* ============== 日历视图 ============== */
.calendar-view {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 20px;
  box-shadow: 0 1px 0 rgba(26, 26, 26, 0.03);
}

/* ---- 工具栏 ---- */
.calendar-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
  flex-wrap: wrap;
  gap: 12px;
}

.calendar-nav {
  display: flex;
  align-items: center;
  gap: 6px;
}

.calendar-nav :deep(.el-button) {
  height: 30px;
  width: 30px;
  padding: 0;
  border-radius: 6px;
  font-size: 16px;
  line-height: 1;
}

.calendar-week-label {
  font-family: var(--stage-serif);
  font-size: 16px;
  color: var(--ink);
  min-width: 190px;
  text-align: center;
  font-weight: 600;
}

.calendar-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--ink-2);
}

.legend-dot {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 2px;
}

/* ---- 日历滚动容器 ---- */
.calendar-scroll {
  border: 1px solid var(--line-2);
  border-radius: 10px;
  overflow: auto;
  height: calc(100vh - 310px);
  min-height: 300px;
  background: var(--card);
  scrollbar-width: thin;
  scrollbar-color: var(--line-2) var(--card);
}

.calendar-scroll::-webkit-scrollbar {
  width: 8px;
  height: 8px;
}

.calendar-scroll::-webkit-scrollbar-track {
  background: var(--card);
}

.calendar-scroll::-webkit-scrollbar-thumb {
  background: var(--line-2);
  border-radius: 4px;
}

.calendar-scroll::-webkit-scrollbar-thumb:hover {
  background: var(--el-color-primary);
}

/* ---- 固定表头行（sticky top） ---- */
.calendar-header {
  display: flex;
  position: sticky;
  top: 0;
  z-index: 3;
  background: var(--paper);
  border-bottom: 1px solid var(--line-2);
  min-width: max-content;
}

.calendar-header .calendar-corner {
  width: 56px;
  flex-shrink: 0;
  height: 48px;
  position: sticky;
  left: 0;
  z-index: 4;
  background: var(--paper);
  border-right: 1px solid var(--line-2);
}

.calendar-header .calendar-day-cols {
  display: flex;
  flex: 1;
  min-width: 0;
}

.calendar-header .calendar-day-head {
  flex: 1;
  min-width: 150px;
  height: 48px;
  padding: 4px 8px;
  text-align: center;
  border-right: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  justify-content: center;
  background: var(--paper);
  box-sizing: border-box;
}

.calendar-header .calendar-day-head:last-child {
  border-right: none;
}

.calendar-header .calendar-day-head.today {
  background: rgba(201, 166, 107, 0.12);
}

.calendar-header .calendar-day-head.today .calendar-weekday {
  color: var(--el-color-primary);
  font-weight: 600;
}

/* ---- 内容区 ---- */
.calendar-body {
  display: flex;
  min-width: max-content;
}

/* ---- 时间轴列（sticky left） ---- */
.calendar-time-col {
  width: 56px;
  flex-shrink: 0;
  position: sticky;
  left: 0;
  z-index: 2;
  background: var(--card);
  border-right: 1px solid var(--line-2);
}

.calendar-hour {
  height: 60px;
  font-size: 10px;
  color: var(--muted);
  font-family: var(--stage-mono);
  text-align: right;
  padding-right: 8px;
  line-height: 60px;
  border-bottom: 1px dashed var(--line);
  box-sizing: border-box;
}

/* ---- 日期列 ---- */
.calendar-day-cols {
  display: flex;
  flex: 1;
  min-width: 0;
}

.calendar-day-col {
  flex: 1;
  min-width: 150px;
  border-right: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  background: var(--card);
  box-sizing: border-box;
}

.calendar-day-col:last-child {
  border-right: none;
}

.calendar-day-col.today {
  background: rgba(201, 166, 107, 0.05);
}

/* ---- 日期表头 ---- */
.calendar-weekday {
  font-size: 10px;
  color: var(--muted);
  letter-spacing: 1px;
  font-family: var(--stage-mono);
}

.calendar-date {
  font-size: 15px;
  font-weight: 600;
  color: var(--ink);
  font-family: var(--stage-mono);
  display: inline-block;
  margin: 2px auto 0;
  line-height: 1.2;
  padding: 0 4px;
}

.calendar-date.today {
  color: var(--el-color-primary);
  position: relative;
}

.calendar-date.today::after {
  content: '';
  position: absolute;
  bottom: -3px;
  left: 50%;
  transform: translateX(-50%);
  width: 20px;
  height: 2px;
  background: var(--el-color-primary);
  border-radius: 1px;
}

/* ---- 日期内容区 ---- */
.calendar-day-body {
  position: relative;
  flex: 1;
}

.calendar-hour-cell {
  height: 60px;
  border-bottom: 1px dashed var(--line);
}

/* ---- 事件卡片 ---- */
.calendar-event {
  position: absolute;
  background: var(--paper);
  border: 1px solid var(--line);
  border-left: 3px solid var(--el-color-primary);
  border-radius: 6px;
  padding: 6px 8px;
  cursor: pointer;
  overflow: hidden;
  box-shadow: 1px 1px 0 rgba(26, 26, 26, 0.05);
  transition: box-shadow 0.15s, border-color 0.15s;
  box-sizing: border-box;
}

.calendar-event:hover {
  box-shadow: 2px 2px 0 rgba(26, 26, 26, 0.1);
  border-color: var(--line-2);
  z-index: 5;
}

.calendar-event.is-compact {
  padding: 4px 6px;
}

.calendar-event.is-compact .calendar-event-time {
  font-size: 9px;
}

.calendar-event.is-compact .calendar-event-name {
  font-size: 11px;
  margin: 1px 0 0;
}

.calendar-event-time {
  font-size: 10px;
  color: var(--muted);
  font-family: var(--stage-mono);
  line-height: 1.2;
}

.calendar-event-name {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink);
  margin: 2px 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  line-height: 1.3;
}

.calendar-event-meta {
  font-size: 10px;
  color: var(--ink-2);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  line-height: 1.2;
}

.calendar-event-foot {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 4px;
}

.calendar-event-bar {
  flex: 1;
  height: 3px;
  background: var(--line);
  border-radius: 2px;
  overflow: hidden;
}

.calendar-event-bar-fill {
  height: 100%;
  border-radius: 2px;
}

.calendar-event-count {
  font-size: 10px;
  color: var(--muted);
  font-family: var(--stage-mono);
}

.calendar-event-full {
  position: absolute;
  top: 4px;
  right: 6px;
  background: var(--el-color-danger);
  color: #fff;
  font-size: 9px;
  padding: 1px 4px;
  border-radius: 3px;
  font-weight: 600;
}

.calendar-event.is-cancelled {
  opacity: 0.45;
  text-decoration: line-through;
}

.calendar-event.is-finished {
  opacity: 0.6;
  background: var(--paper-2);
}

.calendar-event.is-ongoing {
  border-left-color: var(--el-color-success) !important;
  background: rgba(124, 185, 134, 0.06);
}

.calendar-empty {
  text-align: center;
  padding: 48px 0;
  color: var(--muted);
  font-size: 14px;
}
</style>
