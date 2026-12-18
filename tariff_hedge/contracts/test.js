// Compiles the policy and runs it on a local test chain, using the Aug 27 ladder from our LP.
const fs = require('fs');
const path = require('path');
const solc = require('solc');
const ganache = require('ganache');
const { ethers } = require('ethers');

function compile() {
  const sources = {};
  for (const f of ['TariffPolicy.sol', 'Mocks.sol']) sources[f] = { content: fs.readFileSync(path.join(__dirname, 'src', f), 'utf8') };
  const out = JSON.parse(solc.compile(JSON.stringify({
    language: 'Solidity', sources,
    settings: { optimizer: { enabled: true, runs: 200 }, evmVersion: 'paris', outputSelection: { '*': { '*': ['abi', 'evm.bytecode.object'] } } },
  })));
  const errs = (out.errors || []).filter((e) => e.severity === 'error');
  if (errs.length) { console.error(errs.map((e) => e.formattedMessage).join('\n')); process.exit(1); }
  const get = (f, n) => out.contracts[f][n];
  return { Policy: get('TariffPolicy.sol', 'TariffPolicy'), USDC: get('Mocks.sol', 'MockUSDC'), CTF: get('Mocks.sol', 'MockCTF') };
}

let passed = 0, failed = 0;
async function check(name, fn) {
  try { await fn(); passed++; console.log('  ok  ', name); }
  catch (e) { failed++; console.log('  FAIL', name, '\n       ', e.shortMessage || e.message, (e.stack||'').split('\n').slice(1,4).join(' / '), e.transaction && JSON.stringify(e.transaction).slice(0,200)); }
}
async function reverts(p, why) {
  try { await (await p).wait?.(); } catch (e) { if (!why || (e.message || '').includes(why) || (e.data || '').length) return; throw new Error(`reverted for another reason: ${e.message}`); }
  throw new Error('expected a revert');
}
const assert = (c, m) => { if (!c) throw new Error(m); };

(async () => {
  const art = compile();
  const provider = new ethers.BrowserProvider(ganache.provider({ logging: { quiet: true }, wallet: { totalAccounts: 4 }, chain: { hardfork: 'merge' } }));
  const [deployer, importer, keeper, stranger] = await Promise.all([0, 1, 2, 3].map((i) => provider.getSigner(i)));
  const deploy = async (a, signer, ...args) => { const f = new ethers.ContractFactory(a.abi, a.evm.bytecode.object, signer); const c = await f.deploy(...args); await c.waitForDeployment(); return c; };

  const U = 10n ** 6n; // USDC and CTF shares both use 6 decimals on Polygon
  const usdc = await deploy(art.USDC, deployer);
  const ctf = await deploy(art.CTF, deployer, await usdc.getAddress());

  // The Aug 27 ladder from our LP (contracts of "No")
  const ladder = [
    ['No deal by Aug 31', 3703n], ['No deal by Sep 30', 9522n], ['No deal by Oct 31', 20000n], ['No deal by Dec 31', 10000n],
  ];
  const NO = 2n; // Polymarket binaries: Yes is index set 1, No is index set 2
  const legs = [];
  for (const [label] of ladder) {
    const c = ethers.id(label);
    legs.push({ label, conditionId: c, positionId: await ctf.positionId(c, NO), indexSet: NO, shares: 0, paid: 0, closed: false });
  }
  const policy = await deploy(art.Policy, deployer, await ctf.getAddress(), await usdc.getAddress(), await importer.getAddress(), legs);
  const pAddr = await policy.getAddress(), iAddr = await importer.getAddress();
  await (await usdc.mint(await ctf.getAddress(), 100000n * U)).wait(); // collateral backing the shares
  for (let i = 0; i < ladder.length; i++) await (await ctf.mint(iAddr, legs[i].conditionId, NO, ladder[i][1] * U)).wait();

  console.log('TariffPolicy tests');
  await check('importer funds the policy with the ladder shares', async () => {
    for (let i = 0; i < ladder.length; i++) await (await ctf.connect(importer).safeTransferFrom(iAddr, pAddr, legs[i].positionId, ladder[i][1] * U, '0x')).wait();
    for (let i = 0; i < ladder.length; i++) assert((await policy.legs(i)).shares === ladder[i][1] * U, `leg ${i} shares`);
  });

  await check('rejects shares that are not part of the ladder', async () => {
    const other = ethers.id('some other market');
    await (await ctf.mint(iAddr, other, NO, 5n * U)).wait();
    await reverts(ctf.connect(importer).safeTransferFrom(iAddr, pAddr, await ctf.positionId(other, NO), 5n * U, '0x'));
  });

  await check('cannot pay out before UMA resolves the market', async () => {
    await reverts(policy.connect(keeper).settle(0));
  });

  const gas = {};
  await check('Aug 31 resolves "No": a keeper triggers it and the importer gets $3,703', async () => {
    await (await ctf.reportPayouts(legs[0].conditionId, [0, 1])).wait();
    const before = await usdc.balanceOf(iAddr), kBefore = await usdc.balanceOf(await keeper.getAddress());
    const r = await (await policy.connect(keeper).settle(0, { gasLimit: 500000 })).wait();
    gas.settle = r.gasUsed;
    assert((await usdc.balanceOf(iAddr)) - before === 3703n * U, 'importer paid');
    assert((await usdc.balanceOf(await keeper.getAddress())) === kBefore, 'keeper got nothing');
    assert((await usdc.balanceOf(pAddr)) === 0n, 'policy kept nothing');
  });

  await check('the same leg cannot be paid twice', async () => {
    await reverts(policy.connect(keeper).settle(0));
  });

  await check('Sep 30 and Oct 31 resolve "No": $29,522 more to the importer', async () => {
    const before = await usdc.balanceOf(iAddr);
    for (const i of [1, 2]) { await (await ctf.reportPayouts(legs[i].conditionId, [0, 1])).wait(); await (await policy.connect(stranger).settle(i, { gasLimit: 500000 })).wait(); }
    assert((await usdc.balanceOf(iAddr)) - before === 29522n * U, 'paid');
  });

  await check('a stranger cannot take the open Dec 31 leg', async () => {
    await reverts(policy.connect(stranger).release(3));
  });

  await check('if the deal comes, the Dec 31 leg pays $0 (the duty stopped, so no claim)', async () => {
    const snapshot = await provider.send('evm_snapshot', []);
    await (await ctf.reportPayouts(legs[3].conditionId, [1, 0])).wait();
    const before = await usdc.balanceOf(iAddr);
    await (await policy.connect(keeper).settle(3, { gasLimit: 500000 })).wait();
    assert((await usdc.balanceOf(iAddr)) === before, 'paid nothing');
    assert((await policy.legs(3)).closed, 'closed');
    await provider.send('evm_revert', [snapshot]);
  });

  await check('the importer can take the open Dec 31 leg back to sell it early', async () => {
    await (await policy.connect(importer).release(3)).wait();
    assert((await ctf.balanceOf(iAddr, legs[3].positionId)) === 10000n * U, 'shares returned');
    await reverts(policy.connect(keeper).settle(3));
  });

  console.log(`\n${passed} passed, ${failed} failed`);
  console.log(`gas for one payout: ${gas.settle}`);
  fs.writeFileSync(path.join(__dirname, 'test_results.json'), JSON.stringify({ passed, failed, settle_gas: String(gas.settle) }, null, 1));
  process.exit(failed ? 1 : 0);
})();
