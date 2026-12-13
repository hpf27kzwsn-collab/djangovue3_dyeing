<script setup lang="ts">
import {ref,watch} from 'vue'
import {useAccount} from '../../store'
const session=useAccount()
import RecordPicker from './RecordPicker.vue'
const props=defineProps<{partner?:number;kind:string}>()
const value=defineModel<number>()
const selected=ref<any>()
watch(()=>[props.partner,props.kind,value.value],()=>{if(selected.value?.id!==value.value)selected.value=undefined})
function choose(r:any){selected.value=r;value.value=r.id}
</script>
<template>
  <RecordPicker :disabled="!partner||!session.can('finance_generation:links')" :kind="kind" path="/api/plugins/finance/generation-links/"
    :title="!partner?'先选择往来单位':kind==='inventory'?'选择原暂估':kind==='customer-advance'?'选择原预收':'选择原应收'"
    :params="{targets:kind,partner_item:partner}" :selected="selected" clearable @clear="value=undefined" @select="choose"/>
</template>
