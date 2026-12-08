import React from 'react';
import ReactDOM from 'react-dom/client';
import { loader } from '@monaco-editor/react';
import App from './App';
import './styles.css';
import './liquid.css';

loader.config({ paths: { vs: new URL('./vs/', window.location.href).toString() } });

ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode><App /></React.StrictMode>);
