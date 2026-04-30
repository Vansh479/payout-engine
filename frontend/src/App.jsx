import { useState, useEffect, useCallback } from 'react'

const API_BASE = import.meta.env.VITE_API_URL
  ? `${import.meta.env.VITE_API_URL}/api/v1`
  : '/api/v1'

function formatINR(paise) {
  return new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    minimumFractionDigits: 2,
  }).format(paise / 100)
}

function formatDate(iso) {
  return new Date(iso).toLocaleString('en-IN', {
    dateStyle: 'medium',
    timeStyle: 'short',
  })
}

const statusBadge = (status) => {
  const map = {
    pending: 'badge-pending',
    processing: 'badge-processing',
    completed: 'badge-completed',
    failed: 'badge-failed',
  }
  return map[status] || 'badge'
}

export default function App() {
  const [merchantId, setMerchantId] = useState(1)
  const [balance, setBalance] = useState(null)
  const [transactions, setTransactions] = useState([])
  const [payouts, setPayouts] = useState([])
  const [merchants, setMerchants] = useState([])
  const [amount, setAmount] = useState('')
  const [bankAccount, setBankAccount] = useState('')
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const [loading, setLoading] = useState(false)

  const fetchAll = useCallback(() => {
    Promise.all([
      fetch(`${API_BASE}/balance?merchant_id=${merchantId}`).then(r => r.json()),
      fetch(`${API_BASE}/transactions?merchant_id=${merchantId}&limit=30`).then(r => r.json()),
      fetch(`${API_BASE}/payouts/list?merchant_id=${merchantId}`).then(r => r.json()),
      fetch(`${API_BASE}/merchants`).then(r => r.json()),
    ])
      .then(([bal, txns, pays, merchs]) => {
        setBalance(bal)
        setTransactions(txns)
        setPayouts(pays)
        setMerchants(merchs)
      })
      .catch(err => setError('Failed to fetch data: ' + err.message))
  }, [merchantId])

  useEffect(() => {
    fetchAll()
    const interval = setInterval(fetchAll, 5000)
    return () => clearInterval(interval)
  }, [fetchAll])

  const handlePayout = async (e) => {
    e.preventDefault()
    setError('')
    setSuccess('')
    setLoading(true)

    const amountPaise = Math.round(parseFloat(amount) * 100)
    if (isNaN(amountPaise) || amountPaise <= 0) {
      setError('Enter a valid amount')
      setLoading(false)
      return
    }

    const idempotencyKey = crypto.randomUUID()

    try {
      const res = await fetch(`${API_BASE}/payouts`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Idempotency-Key': idempotencyKey,
          'X-Merchant-ID': String(merchantId),
        },
        body: JSON.stringify({
          amount_paise: amountPaise,
          bank_account_id: bankAccount || 'default_acct',
        }),
      })

      const data = await res.json()

      if (!res.ok) {
        setError(data.error || 'Payout failed')
      } else {
        setSuccess(`Payout created! ID: ${data.id}, Status: ${data.status}`)
        setAmount('')
        fetchAll()
      }
    } catch (err) {
      setError('Network error: ' + err.message)
    } finally {
      setLoading(false)
    }
  }

  const selectedMerchant = merchants.find(m => m.id === merchantId)

  return (
    <div className="min-h-screen bg-gray-50">
      {/* Header */}
      <header className="bg-white border-b border-gray-200 sticky top-0 z-10">
        <div className="max-w-6xl mx-auto px-4 py-4 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 bg-indigo-600 rounded-lg flex items-center justify-center">
              <span className="text-white font-bold text-sm">P</span>
            </div>
            <div>
              <h1 className="text-lg font-semibold text-gray-900">Playto Pay</h1>
              <p className="text-xs text-gray-500">Payout Engine</p>
            </div>
          </div>

          <select
            value={merchantId}
            onChange={e => setMerchantId(Number(e.target.value))}
            className="text-sm border border-gray-300 rounded-lg px-3 py-2 bg-white"
          >
            {merchants.map(m => (
              <option key={m.id} value={m.id}>
                {m.name} — {m.business_name}
              </option>
            ))}
          </select>
        </div>
      </header>

      <main className="max-w-6xl mx-auto px-4 py-8 space-y-6">
        {/* Balance Cards */}
        {balance && (
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div className="card">
              <p className="text-sm text-gray-500">Available Balance</p>
              <p className="text-3xl font-bold text-gray-900 mt-1">
                {formatINR(balance.available_balance_paise)}
              </p>
            </div>
            <div className="card">
              <p className="text-sm text-gray-500">Held Balance</p>
              <p className="text-3xl font-bold text-amber-600 mt-1">
                {formatINR(balance.held_balance_paise)}
              </p>
            </div>
            <div className="card">
              <p className="text-sm text-gray-500">Total Credits</p>
              <p className="text-3xl font-bold text-green-600 mt-1">
                {formatINR(balance.total_credits_paise)}
              </p>
            </div>
          </div>
        )}

        {error && (
          <div className="bg-red-50 border border-red-200 rounded-lg p-4 text-red-700 text-sm">
            {error}
          </div>
        )}
        {success && (
          <div className="bg-green-50 border border-green-200 rounded-lg p-4 text-green-700 text-sm">
            {success}
          </div>
        )}

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          {/* Payout Request Form */}
          <div className="card">
            <h2 className="text-base font-semibold text-gray-900 mb-4">Request Payout</h2>
            <form onSubmit={handlePayout} className="space-y-4">
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">
                  Amount (INR)
                </label>
                <input
                  type="number"
                  step="0.01"
                  min="1"
                  value={amount}
                  onChange={e => setAmount(e.target.value)}
                  placeholder="e.g. 5000.00"
                  className="w-full border border-gray-300 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent"
                  required
                />
              </div>
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">
                  Bank Account ID
                </label>
                <input
                  type="text"
                  value={bankAccount}
                  onChange={e => setBankAccount(e.target.value)}
                  placeholder="e.g. acct_12345"
                  className="w-full border border-gray-300 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent"
                />
              </div>
              <button
                type="submit"
                disabled={loading}
                className="w-full bg-indigo-600 text-white rounded-lg px-4 py-2.5 text-sm font-medium hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
              >
                {loading ? 'Processing...' : 'Request Payout'}
              </button>
            </form>
          </div>

          {/* Recent Transactions */}
          <div className="card">
            <h2 className="text-base font-semibold text-gray-900 mb-4">Recent Activity</h2>
            <div className="space-y-2 max-h-80 overflow-y-auto">
              {transactions.length === 0 && (
                <p className="text-sm text-gray-400">No transactions yet.</p>
              )}
              {transactions.map(txn => (
                <div
                  key={txn.id}
                  className="flex items-center justify-between py-2 border-b border-gray-100 last:border-0"
                >
                  <div className="min-w-0">
                    <p className="text-sm text-gray-700 truncate">{txn.description}</p>
                    <p className="text-xs text-gray-400">{formatDate(txn.created_at)}</p>
                  </div>
                  <span className={`text-sm font-medium ml-3 shrink-0 ${
                    txn.type === 'credit' ? 'text-green-600' : 'text-red-600'
                  }`}>
                    {txn.type === 'credit' ? '+' : '-'}{formatINR(Math.abs(txn.amount_paise))}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>

        {/* Payout History */}
        <div className="card">
          <h2 className="text-base font-semibold text-gray-900 mb-4">Payout History</h2>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-gray-200">
                  <th className="text-left py-3 px-2 font-medium text-gray-500">ID</th>
                  <th className="text-left py-3 px-2 font-medium text-gray-500">Amount</th>
                  <th className="text-left py-3 px-2 font-medium text-gray-500">Bank Account</th>
                  <th className="text-left py-3 px-2 font-medium text-gray-500">Status</th>
                  <th className="text-left py-3 px-2 font-medium text-gray-500">Retries</th>
                  <th className="text-left py-3 px-2 font-medium text-gray-500">Created</th>
                </tr>
              </thead>
              <tbody>
                {payouts.length === 0 && (
                  <tr>
                    <td colSpan={6} className="py-8 text-center text-gray-400">
                      No payouts yet.
                    </td>
                  </tr>
                )}
                {payouts.map(p => (
                  <tr key={p.id} className="border-b border-gray-100 hover:bg-gray-50">
                    <td className="py-3 px-2 font-mono text-xs">{p.id}</td>
                    <td className="py-3 px-2 font-medium">{formatINR(p.amount_paise)}</td>
                    <td className="py-3 px-2 font-mono text-xs text-gray-500">{p.bank_account_id}</td>
                    <td className="py-3 px-2">
                      <span className={statusBadge(p.status)}>{p.status}</span>
                      {p.last_error && (
                        <p className="text-xs text-red-500 mt-0.5 truncate max-w-32">{p.last_error}</p>
                      )}
                    </td>
                    <td className="py-3 px-2 text-gray-500">{p.retry_count}</td>
                    <td className="py-3 px-2 text-gray-500 text-xs">{formatDate(p.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </main>
    </div>
  )
}
