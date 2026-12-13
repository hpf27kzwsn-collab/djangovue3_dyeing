import {registerTheme} from 'echarts/core'

export function chartTheme(dark: boolean) {
  const name = dark ? 'dye-dark' : 'dye'
  const style = getComputedStyle(document.documentElement)
  const value = (token:string) => style.getPropertyValue('--dye-'+token).trim()
  const textStyle = {color:value('ink'),fontFamily:value('font')}
  const axis = {
    axisLabel:{color:value('ink-2')},
    splitLine:{lineStyle:{color:value('cloth-line')}},
  }
  registerTheme(name,{
    darkMode:dark,
    color:[value('primary-text'),value('state-success-border'),value('state-warning-border')],
    textStyle,
    title:{textStyle},
    legend:{textStyle},
    categoryAxis:axis,
    valueAxis:axis,
    tooltip:{backgroundColor:value('surface'),borderColor:value('cloth-line'),textStyle},
  })
  return name
}
