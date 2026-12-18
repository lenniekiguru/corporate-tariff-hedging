// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

/// Test doubles that follow the same rules as USDC.e and Gnosis's Conditional Tokens.
contract MockUSDC {
    mapping(address => uint256) public balanceOf;
    function mint(address to, uint256 a) external { balanceOf[to] += a; }
    function transfer(address to, uint256 a) external returns (bool) {
        require(balanceOf[msg.sender] >= a, "balance");
        balanceOf[msg.sender] -= a; balanceOf[to] += a; return true;
    }
}

interface IReceiver {
    function onERC1155Received(address, address, uint256, uint256, bytes calldata) external returns (bytes4);
}

contract MockCTF {
    MockUSDC public immutable usdc;
    mapping(uint256 => mapping(address => uint256)) internal bal;
    mapping(bytes32 => uint256[]) public numerators;
    mapping(bytes32 => uint256) public payoutDenominator;

    constructor(MockUSDC _usdc) { usdc = _usdc; }

    function positionId(bytes32 conditionId, uint256 indexSet) public pure returns (uint256) {
        return uint256(keccak256(abi.encode(conditionId, indexSet)));
    }
    function balanceOf(address o, uint256 id) external view returns (uint256) { return bal[id][o]; }
    function mint(address to, bytes32 c, uint256 indexSet, uint256 a) external { bal[positionId(c, indexSet)][to] += a; }

    function safeTransferFrom(address from, address to, uint256 id, uint256 a, bytes calldata data) external {
        require(from == msg.sender, "not owner");
        require(bal[id][from] >= a, "balance");
        bal[id][from] -= a; bal[id][to] += a;
        if (to.code.length > 0) {
            require(IReceiver(to).onERC1155Received(msg.sender, from, id, a, data) == IReceiver.onERC1155Received.selector, "rejected");
        }
    }

    /// What UMA's adapter does when it resolves a market: [Yes, No] payouts.
    function reportPayouts(bytes32 c, uint256[] calldata p) external {
        require(payoutDenominator[c] == 0, "resolved");
        numerators[c] = p; payoutDenominator[c] = p[0] + p[1];
    }

    function redeemPositions(MockUSDC collateral, bytes32, bytes32 c, uint256[] calldata indexSets) external {
        uint256 den = payoutDenominator[c];
        require(den > 0, "not resolved");
        uint256 total;
        for (uint256 i = 0; i < indexSets.length; i++) {
            uint256 id = positionId(c, indexSets[i]);
            uint256 n = bal[id][msg.sender];
            bal[id][msg.sender] = 0;
            uint256 slot = indexSets[i] == 1 ? 0 : 1;
            total += n * numerators[c][slot] / den;
        }
        if (total > 0) require(collateral.transfer(msg.sender, total), "pay");
    }
}
