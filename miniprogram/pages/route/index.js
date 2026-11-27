const service = require('../../services/task')
const auth = require('../../utils/auth')
const { chinaBusinessDateTime } = require('../../utils/business-clock')

function coordinates(item) {
  if (item?.latitude == null || item?.longitude == null || item.latitude === '' || item.longitude === '') return null
  const latitude = Number(item.latitude)
  const longitude = Number(item.longitude)
  return Number.isFinite(latitude) && Math.abs(latitude) <= 90
    && Number.isFinite(longitude) && Math.abs(longitude) <= 180 ? { latitude, longitude } : null
}

function marker(id, position, title, label, color) {
  return { id, ...position, title, label: { content: label, color: '#ffffff', bgColor: color, padding: 5 } }
}

Page({
  data: {
    task: null, markers: [], points: [], polyline: [], center: null,
    error: '', sharedLocation: '', locationError: '', locationLabel: '', locating: false, hasLocation: false, canOpenSettings: false,
    roadLoading: false, roadError: '', roadSummary: null
  },
  async onLoad(options) {
    if (!auth.ensureLogin()) return
    const session = auth.getSessionVersion()
    try {
      const task = await service.getTask(Number(options.id))
      if (session !== auth.getSessionVersion()) return
      const stops = task.stops.map(item => ({ ...item, position: coordinates(item) }))
      const origin = coordinates(task.origin)
      const markers = origin ? [marker(0, origin, task.origin.name, '仓', '#1769e0')] : []
      stops.filter(item => item.position).forEach(item => {
        markers.push(marker(item.sequence, item.position, item.store_name, String(item.sequence), '#b95919'))
      })
      const points = markers.map(({ latitude, longitude }) => ({ latitude, longitude }))
      this.setData({
        task: { ...task, stops, hasOrigin: !!origin }, markers, points,
        center: points[0] || null,
        polyline: points.length > 1 ? [{ points, color: '#1769e0', width: 4, dottedLine: true }] : []
      })
    } catch (error) {
      if (session === auth.getSessionVersion()) this.setData({ error: error.message })
    }
  },
  locate() { this.readLocation(false) },
  share() { this.readLocation(true) },
  clearDeviceLocation() {
    this.devicePosition = null
    const points = this.data.markers.map(({ latitude, longitude }) => ({ latitude, longitude }))
    this.setData({ hasLocation: false, locationLabel: '', points, center: points[0] || null })
  },
  readLocation(share) {
    const platform = wx.getDeviceInfo?.()?.platform || wx.getSystemInfoSync?.()?.platform
    if (share && platform !== 'android' && platform !== 'ios') {
      this.setData({ locationError: '请使用微信真机共享设备位置' })
      return
    }
    if (this.data.locating || !auth.ensureLogin()) return
    const session = auth.getSessionVersion()
    this.setData({ locating: true, locationError: '', canOpenSettings: false })
    wx.getLocation({
      type: 'gcj02', isHighAccuracy: true,
      success: async result => {
        if (session !== auth.getSessionVersion()) return
        const position = coordinates(result)
        if (!position) {
          this.clearDeviceLocation()
          this.setData({ locationError: '设备未返回有效坐标' })
          return
        }
        this.setData({
          hasLocation: true, center: position,
          locationLabel: platform === 'devtools' ? '蓝点为开发者工具模拟定位' : '蓝点为当前设备定位',
          points: this.data.markers.map(({ latitude, longitude }) => ({ latitude, longitude })).concat(position)
        })
        this.devicePosition = (platform === 'android' || platform === 'ios') ? { ...position, readAt: Date.now() } : null
        if (share) {
          try {
            await service.shareLocation(this.data.task.id, {
              latitude: position.latitude.toFixed(6), longitude: position.longitude.toFixed(6)
            })
            if (session === auth.getSessionVersion()) this.setData({ sharedLocation: '本次定位已共享给调度员' })
          } catch {
            if (session === auth.getSessionVersion()) this.setData({ locationError: '共享位置失败，请核对任务状态或网络' })
          }
        }
      },
      fail: () => {
        if (session !== auth.getSessionVersion()) return
        this.clearDeviceLocation()
        wx.getSetting({
          success: settings => {
            if (session !== auth.getSessionVersion()) return
            const denied = settings.authSetting['scope.userLocation'] === false
            this.setData({
              canOpenSettings: denied,
              locationError: denied ? '定位授权已关闭，可在设置中开启' : '暂时无法定位，请检查定位服务、隐私授权和网络'
            })
          },
          fail: () => {
            if (session === auth.getSessionVersion()) this.setData({ locationError: '暂时无法读取定位权限' })
          }
        })
      },
      complete: () => {
        if (session === auth.getSessionVersion()) this.setData({ locating: false })
      }
    })
  },
  openSettings() {
    wx.openSetting({ fail: () => wx.showToast({ title: '无法打开定位设置', icon: 'none' }) })
  },
  async planRoad(event) {
    if (this.data.roadLoading || !auth.ensureLogin()) return
    const task = this.data.task
    const stop = task?.stops.find(item => item.sequence === Number(event.currentTarget.dataset.sequence))
    if (!stop) return
    const session = auth.getSessionVersion()
    const device = this.devicePosition
    const position = device && Date.now() - device.readAt < 60000
      ? { latitude: device.latitude.toFixed(6), longitude: device.longitude.toFixed(6) } : null
    this.setData({ roadLoading: true, roadError: '' })
    try {
      const route = await service.getRoadLeg(task.id, stop.id, position)
      if (session !== auth.getSessionVersion()) return
      const destination = coordinates(route.destination)
      const line = route.points.map(coordinates)
      if (!destination || line.length < 2 || line.some(point => !point)) throw new Error('地图服务未返回有效道路路线')
      const arrival = chinaBusinessDateTime(route.estimated_arrival_at)
      const markers = this.data.markers.filter(item => item.id !== stop.sequence)
      markers.push(marker(stop.sequence, destination, stop.store_name, String(stop.sequence), '#b95919'))
      this.setData({
        task: { ...task, stops: task.stops.map(item => item.id === stop.id
          ? { ...item, position: destination, geocoded: route.destination_source === 'TENCENT_GEOCODE' } : item) },
        markers, center: line[0], points: [line[0], destination],
        polyline: [{ points: line, color: '#1769e0', width: 5 }],
        roadSummary: {
          stop: stop.store_name, kilometers: (route.distance_meters / 1000).toFixed(1),
          minutes: Math.ceil(route.duration_seconds / 60),
          arrival: arrival.slice(11, 16),
        }
      })
    } catch (error) {
      if (session === auth.getSessionVersion()) {
        this.setData({ roadError: error.businessCode === 'MAP_NOT_CONFIGURED' ? '道路服务未配置' : error.message })
      }
    } finally {
      if (session === auth.getSessionVersion()) this.setData({ roadLoading: false })
    }
  },
  navigate(event) {
    if (!auth.ensureLogin()) return
    const stop = this.data.task?.stops.find(item => item.sequence === Number(event.currentTarget.dataset.sequence))
    if (!stop?.position) { wx.showToast({ title: '该门店暂无坐标', icon: 'none' }); return }
    wx.openLocation({
      ...stop.position, name: stop.store_name, address: stop.address || '',
      fail: () => wx.showToast({ title: '无法打开地图，请检查网络或地图服务', icon: 'none' })
    })
  }
})
