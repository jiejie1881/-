const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { runInNewContext } = require('node:vm')
const businessClock = require('../utils/business-clock')

function routePage(wx, sharing, planning) {
  let page
  const task = {
    id: 10, status: 'DELIVERING', coordinate_source: 'DEMO_PRESET',
    origin: { name: '演示仓库', latitude: '28.2', longitude: '112.8' },
    stops: [{ id: 1, sequence: 1, store_name: '演示门店', latitude: '28.3', longitude: '112.9' },
      { id: 2, sequence: 2, store_name: '缺少坐标', latitude: null, longitude: null }],
  }
  runInNewContext(readFileSync(join(__dirname, '../pages/route/index.js'), 'utf8'), {
    wx, Page(value) { page = value },
    require(name) {
      if (name.endsWith('/business-clock')) return businessClock
      if (name.endsWith('/auth')) return { ensureLogin: () => true, getSessionVersion: () => 1 }
      return { getTask: async () => task, shareLocation: sharing, getRoadLeg: planning }
    },
  })
  return { ...page, data: { ...page.data }, setData(values) { Object.assign(this.data, values) } }
}

test('map only uses valid supplied task coordinates and labels demo source', async () => {
  const page = routePage({}, () => assert.fail('location was published unexpectedly'))
  await page.onLoad({ id: 10 })
  assert.equal(page.data.markers.length, 2)
  assert.equal(page.data.task.coordinate_source, 'DEMO_PRESET')
  assert.equal(page.data.task.stops[1].position, null)
  assert.equal(page.data.hasLocation, false)
  assert.equal(page.data.polyline[0].dottedLine, true)
})

test('denied GPS permission keeps business markers and does not share', async () => {
  const wx = { getLocation: options => { options.fail(); options.complete() },
    getSetting: options => options.success({ authSetting: { 'scope.userLocation': false } }) }
  const page = routePage(wx, () => assert.fail('location was published unexpectedly'))
  await page.onLoad({ id: 10 })
  page.locate()
  assert.equal(page.data.hasLocation, false)
  assert.equal(page.data.canOpenSettings, true)
  assert.equal(page.data.markers.length, 2)
})

test('simulator sharing never sends a GPS write', async () => {
  const wx = { getDeviceInfo: () => ({ platform: 'devtools' }), getLocation: () => assert.fail('getLocation for sharing') }
  const page = routePage(wx, () => assert.fail('simulator share'))
  await page.onLoad({ id: 10 })
  page.share()
  assert.match(page.data.locationError, /真机/)
})

test('an invalid location clears the last blue point and excludes stale GPS from a road request', async () => {
  let locationRead = 0
  const wx = {
    getDeviceInfo: () => ({ platform: 'android' }),
    getLocation(options) {
      options.success(locationRead++ === 0 ? { latitude: 28.17, longitude: 113.05 } : { latitude: 113.05, longitude: 28.17 })
      options.complete()
    }
  }
  const page = routePage(wx, () => assert.fail('location was shared'), async (_taskId, _stopId, position) => {
    assert.equal(position, null)
    return {
      destination: { latitude: 28.3, longitude: 112.9 },
      points: [{ latitude: 28.2, longitude: 112.8 }, { latitude: 28.3, longitude: 112.9 }],
      distance_meters: 1000, duration_seconds: 60,
    }
  })
  await page.onLoad({ id: 10 })
  page.locate()
  assert.equal(page.data.hasLocation, true)
  page.locate()
  assert.equal(page.data.hasLocation, false)
  assert.equal(page.data.points.length, 2)
  assert.equal(page.data.locationError, '设备未返回有效坐标')
  await page.planRoad({ currentTarget: { dataset: { sequence: '1' } } })
  assert.equal(page.data.roadError, '')
})

test('road preview uses the provider distance and resolved map point', async () => {
  const page = routePage({}, () => assert.fail('location was shared'), async (taskId, stopId, position) => {
    assert.equal(taskId, 10)
    assert.equal(stopId, 2)
    assert.equal(position, null)
    const destination = { latitude: '28.4', longitude: '113.1' }
    return {
      destination, destination_source: 'TENCENT_GEOCODE', points: [{ latitude: 28.3, longitude: 112.9 }, destination],
      distance_meters: 4500, duration_seconds: 420, estimated_arrival_at: '2026-11-19T17:02:00Z',
    }
  })
  await page.onLoad({ id: 10 })
  await page.planRoad({ currentTarget: { dataset: { sequence: '2' } } })
  assert.equal(page.data.roadSummary.kilometers, '4.5')
  assert.equal(page.data.roadSummary.minutes, 7)
  assert.equal(page.data.roadSummary.arrival, '01:02')
  assert.equal(page.data.task.stops[1].position.longitude, 113.1)
  assert.equal(page.data.polyline[0].dottedLine, undefined)
})
