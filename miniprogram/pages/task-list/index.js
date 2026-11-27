const service = require('../../services/task')
const auth = require('../../utils/auth')
const filters = [
  { id: 'ALL', label: '全部' }, { id: 'PUBLISHED', label: '待执行' },
  { id: 'DELIVERING', label: '执行中' }, { id: 'COMPLETED', label: '已完成' },
  { id: 'EXCEPTION', label: '异常' }
]
const statusText = { PUBLISHED: '待执行', DELIVERING: '执行中', COMPLETED: '已完成', MIXED: '部分执行' }

Page({
  data: { tasks: [], visibleTasks: [], filters, filter: 'ALL', loading: false, error: '' },
  onShow() { if (auth.ensureLogin()) this.load() },
  onPullDownRefresh() { this.load().finally(() => wx.stopPullDownRefresh()) },
  async load() {
    const session = auth.getSessionVersion()
    this.setData({ loading: true, error: '', tasks: [], visibleTasks: [] })
    try {
      const tasks = await service.getTodayTasks()
      if (session !== auth.getSessionVersion()) return
      this.setData({ tasks: tasks.map(task => ({ ...task, statusText: statusText[task.status] || task.status })) })
      this.applyFilter(this.data.filter)
    } catch (error) {
      if (session === auth.getSessionVersion()) this.setData({ error: error.message })
    } finally { this.setData({ loading: false }) }
  },
  selectFilter(event) { this.applyFilter(event.currentTarget.dataset.id) },
  applyFilter(filter) {
    const visibleTasks = this.data.tasks.filter(task => filter === 'ALL'
      || (filter === 'EXCEPTION' ? task.failed_stop_count > 0 : task.status === filter || filter === 'DELIVERING' && task.status === 'MIXED'))
    this.setData({ filter, visibleTasks })
  },
  openTask(event) { wx.navigateTo({ url: '/pages/task-detail/index?id=' + event.currentTarget.dataset.id }) }
})
