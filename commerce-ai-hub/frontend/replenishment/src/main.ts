import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import './styles/tokens.css'

createApp(App).use(createPinia()).mount(document.querySelector('#replenishment-app') || '#app')
